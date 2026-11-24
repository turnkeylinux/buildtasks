#!/usr/bin/env python3
"""Create an EBS snapshot from nonzero blocks of an unmounted worker disk."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
import json
from pathlib import Path
import shlex
import struct
import subprocess
import time

import boto3
from botocore.config import Config

# EC2 can report an attachment before the guest enumerates its NVMe device.
DEVICE_WAIT = r'''
def find_volume_device(volume, timeout=120):
 serial=volume.replace('-','')
 deadline=time.monotonic()+timeout
 while True:
  rows=subprocess.check_output(['lsblk','-dnpo','NAME,SERIAL'],text=True).splitlines()
  disks=[r.split()[0] for r in rows if len(r.split())==2 and r.split()[1]==serial]
  if len(disks)>1:
   raise RuntimeError('Multiple block devices have the requested volume serial')
  if disks:
   return disks[0]
  if time.monotonic()>=deadline:
   raise RuntimeError('Timed out waiting for the requested volume serial')
  time.sleep(1)
'''

# The worker receives no AWS credentials. stdout is a framed binary stream.
WORKER = r'''
import os,stat,struct,subprocess,sys,time,zlib
__DEVICE_WAIT__
volume=sys.argv[1]
path=find_volume_device(volume);assert stat.S_ISBLK(os.stat(path).st_mode)
assert int(subprocess.check_output(['blockdev','--getsize64',path]))==int(sys.argv[2])*1024**3
assert not subprocess.check_output(['lsblk','-nr','-o','MOUNTPOINTS',path],text=True).strip()
blocksize=512*1024;zero=bytes(blocksize);out=sys.stdout.buffer
with open(path,'rb',buffering=0) as source:
 index=0
 while True:
  data=source.read(blocksize)
  if not data:break
  assert len(data)==blocksize
  if data!=zero:
   compressed=zlib.compress(data,1)
   out.write(struct.pack('!QI',index,len(compressed)));out.write(compressed)
  index+=1
out.write(struct.pack('!QI',2**64-1,0));out.flush()
print('DISK_BLOCKS_READ='+str(index),file=sys.stderr)
'''.replace('__DEVICE_WAIT__', DEVICE_WAIT)

# The controller signs one snapshot/block/checksum at a time. Only those
# short-lived URLs cross SSH; the regional worker sends bytes directly to EBS.
REGIONAL_WORKER = r'''
import base64,concurrent.futures,hashlib,json,os,signal,stat,subprocess,sys,time,urllib.request
__DEVICE_WAIT__
volume=sys.argv[1]
path=find_volume_device(volume);assert stat.S_ISBLK(os.stat(path).st_mode)
assert int(subprocess.check_output(['blockdev','--getsize64',path]))==int(sys.argv[2])*1024**3
assert not subprocess.check_output(['lsblk','-nr','-o','MOUNTPOINTS',path],text=True).strip()
size=512*1024;zero=bytes(size);count=0;disk_sha256=hashlib.sha256()
with open(path,'rb',buffering=0) as source:
 first=hashlib.sha256();disk_blocks=0
 while True:
  data=source.read(size)
  if not data:break
  assert len(data)==size
  first.update(data);disk_blocks+=1
assert disk_blocks==int(sys.argv[2])*2048
print(json.dumps({'source_disk_sha256':first.hexdigest(),'disk_blocks':disk_blocks}),flush=True)
assert sys.stdin.readline().strip()=='continue'
def send(batch):
 global count
 # Bound the whole batch, including socket writes and retries. This lets a
 # resumed controller wait until any earlier signed upload must have stopped.
 signal.alarm(110)
 meta=[{'index':index,'checksum':base64.b64encode(hashlib.sha256(data).digest()).decode()} for index,data in batch]
 print(json.dumps({'blocks':meta}),flush=True)
 urls=json.loads(sys.stdin.readline())
 assert len(urls)==len(batch)
 def upload(item):
  (index,data),entry,url=item
  headers={'x-amz-Data-Length':str(size),'x-amz-Checksum':entry['checksum'],'x-amz-Checksum-Algorithm':'SHA256'}
  for attempt in range(4):
   try:
    request=urllib.request.Request(url,data=data,method='PUT',headers=headers)
    with urllib.request.urlopen(request,timeout=90) as response:
     assert response.status==201 and response.headers.get('x-amz-checksum')==entry['checksum']
    return
   except (urllib.error.URLError,TimeoutError):
    if attempt==3: raise RuntimeError('regional block upload failed') from None
 with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
  list(pool.map(upload,zip(batch,meta,urls)))
 signal.alarm(0)
 count+=len(batch)
with open(path,'rb',buffering=0) as source:
 batch=[];index=0
 while True:
  data=source.read(size)
  if not data:break
  assert len(data)==size
  disk_sha256.update(data)
  if data!=zero: batch.append((index,data))
  if len(batch)==16:send(batch);batch=[]
  index+=1
 if batch:send(batch)
assert disk_sha256.hexdigest()==first.hexdigest()
print(json.dumps({'done':count,'disk_blocks':index,'source_disk_sha256':disk_sha256.hexdigest()}),flush=True)
'''.replace('__DEVICE_WAIT__', DEVICE_WAIT)


def sign_batch(ebs, snapshot, entries, previous, limit):
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
        raise ValueError('Invalid regional block batch')
    urls = []
    for entry in entries:
        if set(entry) != {'index', 'checksum'}:
            raise ValueError('Invalid regional block metadata')
        index, checksum = entry['index'], entry['checksum']
        if type(index) is not int or not previous < index < limit:
            raise ValueError('Invalid regional block index')
        try:
            digest = base64.b64decode(checksum, validate=True)
        except (ValueError, TypeError):
            raise ValueError('Invalid regional block checksum') from None
        if len(digest) != 32 or base64.b64encode(digest).decode() != checksum:
            raise ValueError('Invalid regional block checksum')
        urls.append(ebs.generate_presigned_url('put_snapshot_block', Params={
            'SnapshotId': snapshot, 'BlockIndex': index, 'BlockData': b'', 'DataLength': 512*1024,
            'Checksum': checksum, 'ChecksumAlgorithm': 'SHA256'}, ExpiresIn=300, HttpMethod='PUT'))
        previous = index
    return urls, previous


def regional_stream(ebs, ssh, volume, size, snapshot, log, checkpoint=None, source_checkpoint=None):
    command = 'sudo python3 -c ' + shlex.quote(REGIONAL_WORKER) + ' ' + shlex.quote(volume) + ' ' + str(size)
    with log.open('wb') as errors:
        process = subprocess.Popen([*ssh, command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, text=True)
        entries, previous, finished, source_digest = [], -1, False, None
        try:
            for line in process.stdout:
                message = json.loads(line)
                if set(message) == {'source_disk_sha256', 'disk_blocks'}:
                    digest = message['source_disk_sha256']
                    if (source_digest is not None or message['disk_blocks'] != size*2048 or
                            not isinstance(digest, str) or len(digest) != 64 or
                            any(c not in '0123456789abcdef' for c in digest)):
                        raise ValueError('Invalid regional source scan')
                    if source_checkpoint is not None:
                        source_checkpoint(digest)
                    source_digest = digest
                    process.stdin.write('continue\n')
                    process.stdin.flush()
                    continue
                if 'done' in message:
                    digest = message.get('source_disk_sha256')
                    if (set(message) != {'done', 'disk_blocks', 'source_disk_sha256'} or
                            message['done'] != len(entries) or message['disk_blocks'] != size*2048 or
                            digest != source_digest or not isinstance(digest, str) or len(digest) != 64 or
                            any(c not in '0123456789abcdef' for c in digest)):
                        raise ValueError('Incomplete regional disk scan')
                    finished = True
                    break
                if set(message) != {'blocks'} or source_digest is None:
                    raise ValueError('Invalid regional worker response')
                urls, previous = sign_batch(ebs, snapshot, message['blocks'], previous, size*2048)
                if checkpoint is not None:
                    checkpoint(entries, message['blocks'])
                process.stdin.write(json.dumps(urls) + '\n')
                process.stdin.flush()
                entries.extend(message['blocks'])
            if not finished or process.wait() != 0:
                raise RuntimeError('Regional worker did not complete the disk scan')
            return {'entries': entries, 'source_disk_sha256': digest, 'source_block_count': size*2048}
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            process.stdin.close()
            process.stdout.close()


def read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size-len(data))
        if not chunk:
            raise RuntimeError('Worker block stream ended prematurely')
        data.extend(chunk)
    return bytes(data)


def finish_regional(ebs, ec2, state, record, volume, size, description, tags, source_binding):
    binding = {'source_volume': volume, 'volume_size': size, 'description': description, 'tags': tags,
               'source_binding': source_binding}
    if any(record.get(key) != value for key, value in binding.items()):
        raise ValueError('Regional completion intent differs from source binding')
    entries = record['entries']
    if len(entries) != record['blocks'] or any(
            set(entry) != {'index', 'checksum'} or type(entry.get('index')) is not int or not 0 <= entry['index'] < size*2048
            or (pos and entries[pos-1]['index'] >= entry['index'])
            for pos, entry in enumerate(entries)):
        raise ValueError('Invalid regional completion block inventory')
    try:
        if any(len(base64.b64decode(entry['checksum'], validate=True)) != 32 or
               base64.b64encode(base64.b64decode(entry['checksum'], validate=True)).decode() != entry['checksum']
               for entry in entries):
            raise ValueError('Invalid regional completion block checksum')
    except (TypeError, ValueError):
        raise ValueError('Invalid regional completion block checksum') from None
    aggregate = base64.b64encode(hashlib.sha256(
        b''.join(base64.b64decode(entry['checksum']) for entry in entries)).digest()).decode()
    if aggregate != record['aggregate_checksum'] or aggregate != record['aggregate_sha256']:
        raise ValueError('Regional completion checksum differs from intent')
    index_body = ''.join(str(entry['index'])+'\n' for entry in entries).encode()
    if (record['index_path'] != state.with_suffix('.indices').name or
            hashlib.sha256(index_body).hexdigest() != record['index_sha256'] or
            (state.parent / record['index_path']).read_bytes() != index_body or
            record['nonzero_block_count'] != len(entries) or record['source_block_count'] != size*2048 or
            len(record['source_disk_sha256']) != 64 or
            any(c not in '0123456789abcdef' for c in record['source_disk_sha256'])):
        raise ValueError('Regional completion index evidence differs')
    metadata_body = ''.join(json.dumps(entry, sort_keys=True, separators=(',', ':'))+'\n' for entry in entries).encode()
    if (record['metadata_path'] != state.with_suffix('.jsonl').name or
            hashlib.sha256(metadata_body).hexdigest() != record['metadata_sha256'] or
            (state.parent / record['metadata_path']).read_bytes() != metadata_body):
        raise ValueError('Regional completion metadata evidence differs')
    snapshots = ec2.describe_snapshots(SnapshotIds=[record['snapshot']], OwnerIds=['self'])['Snapshots']
    if len(snapshots) != 1:
        raise ValueError('Regional snapshot is unavailable')
    snapshot = snapshots[0]
    actual_tags = {item['Key']: item['Value'] for item in snapshot.get('Tags', [])}
    if (snapshot['VolumeSize'] != size or snapshot['Description'] != description or
            not {item['Key']: item['Value'] for item in tags}.items() <= actual_tags.items()):
        raise ValueError('Regional snapshot provider binding differs')
    if snapshot['State'] == 'pending' and record.get('completion_attempted_at'):
        # A previous accepted request may still be sealing. Give it time to
        # finish before considering another request for this same snapshot.
        for attempt in range(12):
            time.sleep(5)
            snapshot, = ec2.describe_snapshots(SnapshotIds=[record['snapshot']], OwnerIds=['self'])['Snapshots']
            if snapshot['State'] != 'pending':
                break
    if snapshot['State'] == 'pending':
        record['completion_attempted_at'] = time.time()
        pending = state.with_suffix('.pending')
        pending.write_text(json.dumps(record, indent=2)+'\n')
        pending.replace(state)
        ebs.complete_snapshot(SnapshotId=record['snapshot'], ChangedBlocksCount=len(entries),
                              Checksum=aggregate, ChecksumAlgorithm='SHA256', ChecksumAggregationMethod='LINEAR')
    elif snapshot['State'] != 'completed':
        raise ValueError('Regional snapshot is in an unexpected provider state')
    for attempt in range(360):
        snapshot, = ec2.describe_snapshots(SnapshotIds=[record['snapshot']], OwnerIds=['self'])['Snapshots']
        if snapshot['State'] == 'completed':
            break
        if snapshot['State'] != 'pending':
            raise ValueError('Regional snapshot completion failed')
        time.sleep(5)
    else:
        raise RuntimeError('Regional snapshot completion timed out')
    expected = [entry['index'] for entry in entries]
    for attempt in range(60):
        try:
            actual = []
            args = {'SnapshotId': record['snapshot'], 'MaxResults': 10000}
            while True:
                response = ebs.list_snapshot_blocks(**args)
                actual.extend(block['BlockIndex'] for block in response['Blocks'])
                if not response.get('NextToken'):
                    break
                args['NextToken'] = response['NextToken']
            break
        except ebs.exceptions.ResourceNotFoundException:
            time.sleep(5)
    else:
        raise RuntimeError('Completed regional snapshot is unavailable for index verification')
    if actual != expected:
        raise ValueError('Completed regional snapshot block index inventory differs')
    record['status'] = 'COMPLETION_REQUESTED'
    pending = state.with_suffix('.pending')
    pending.write_text(json.dumps(record, indent=2)+'\n')
    pending.replace(state)
    return record


def create_snapshot(ebs, ssh, volume, size, description, tags, state, *, regional_upload=False, ec2=None,
                    source_binding=None):
    import zlib
    state = Path(state)
    record = None
    if state.exists():
        if regional_upload:
            record = json.loads(state.read_text())
            if record.get('status') in ('COMPLETING', 'COMPLETION_REQUESTED'):
                return finish_regional(ebs, ec2, state, record, volume, size, description, tags, source_binding)
            if record.get('status') != 'STREAMING':
                raise ValueError('Snapshot state already exists; inspect it before resuming')
            binding = {'source_volume':volume, 'volume_size':size, 'description':description,
                       'tags':tags, 'source_binding':source_binding}
            if any(record.get(key) != value for key, value in binding.items()):
                raise ValueError('Regional streaming source binding differs')
            delay = record.get('safe_after', 0) - time.time()
            if delay > 0:
                time.sleep(delay)
            image, = ec2.describe_snapshots(SnapshotIds=[record['snapshot']], OwnerIds=['self'])['Snapshots']
            actual_tags = {entry['Key']:entry['Value'] for entry in image.get('Tags', [])}
            if (image['State'] != 'pending' or image['VolumeSize'] != size or image['Description'] != description
                    or not {entry['Key']:entry['Value'] for entry in tags}.items() <= actual_tags.items()):
                raise ValueError('Regional streaming snapshot provider binding differs')
        else:
            raise ValueError('Snapshot state already exists; inspect it before resuming')
    # A repeated request for the same batch and source must recover the same
    # provider-side snapshot if the first response was lost.
    token = hashlib.sha256(json.dumps([volume, size, description, tags], sort_keys=True).encode()).hexdigest()
    if record is None:
        response = ebs.start_snapshot(VolumeSize=size, Description=description, Encrypted=False, Tags=tags,
                                      ClientToken=token)
        snapshot = response['SnapshotId']
        record = {'snapshot': snapshot, 'source_volume': volume, 'volume_size': size, 'status': 'STREAMING',
                  'blocks': 0, 'entries': [], 'description': description, 'tags': tags, 'source_binding': source_binding}
    else:
        snapshot = record['snapshot']
    def save():
        pending = state.with_suffix('.pending')
        pending.write_text(json.dumps(record, indent=2)+'\n')
        pending.replace(state)
    save()
    if regional_upload:
        try:
            def source_checkpoint(digest):
                if record.get('source_disk_sha256') not in (None, digest):
                    raise ValueError('Regional source disk changed during snapshot retry')
                record['source_disk_sha256'] = digest
                save()

            def checkpoint(done, batch):
                combined = done + batch
                previous = record['entries']
                shared = min(len(previous), len(combined))
                if previous[:shared] != combined[:shared]:
                    raise ValueError('Regional source changed during snapshot retry')
                if len(combined) > len(previous):
                    record['entries'] = combined
                # URLs expire in five minutes; allow an additional request timeout
                # before another worker may upload to the same snapshot.
                record['safe_after'] = time.time() + 400
                save()

            scan = regional_stream(ebs, ssh, volume, size, snapshot, state.with_suffix('.worker.log'),
                                   checkpoint, source_checkpoint)
            entries = scan['entries']
            if entries != record['entries']:
                raise ValueError('Regional retry finished before its previous checkpoint')
            count = len(entries)
            aggregate = base64.b64encode(hashlib.sha256(
                b''.join(base64.b64decode(entry['checksum']) for entry in entries)).digest()).decode()
            index_body = ''.join(str(entry['index'])+'\n' for entry in entries).encode()
            index_path = state.with_suffix('.indices')
            index_pending = index_path.with_suffix('.indices.pending')
            index_pending.write_bytes(index_body)
            index_pending.replace(index_path)
            metadata_body = ''.join(json.dumps(entry, sort_keys=True, separators=(',', ':'))+'\n' for entry in entries).encode()
            metadata_path = state.with_suffix('.jsonl')
            metadata_pending = metadata_path.with_suffix('.jsonl.pending')
            metadata_pending.write_bytes(metadata_body)
            metadata_pending.replace(metadata_path)
            record.update(status='COMPLETING', blocks=count, uploaded_bytes=count*512*1024,
                          entries=entries, aggregate_checksum=aggregate, aggregate_sha256=aggregate,
                          index_path=index_path.name, index_sha256=hashlib.sha256(index_body).hexdigest(),
                          metadata_path=metadata_path.name, metadata_sha256=hashlib.sha256(metadata_body).hexdigest(),
                          nonzero_block_count=count, source_block_count=scan['source_block_count'],
                          source_disk_sha256=scan['source_disk_sha256'], description=description, tags=tags,
                          source_binding=source_binding)
            save()
            return finish_regional(ebs, ec2, state, record, volume, size, description, tags, source_binding)
        except BaseException as exc:
            record['error'] = type(exc).__name__
            save()
            raise
    command = 'sudo python3 -c ' + shlex.quote(WORKER) + ' ' + shlex.quote(volume) + ' ' + str(size)
    process = subprocess.Popen([*ssh, command], stdout=subprocess.PIPE, stderr=state.with_suffix('.worker.log').open('wb'))
    pending = set()
    count = 0
    previous = -1
    def upload(index, data):
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode()
        ebs.put_snapshot_block(SnapshotId=snapshot, BlockIndex=index, BlockData=data,
                               DataLength=len(data), Checksum=checksum, ChecksumAlgorithm='SHA256')
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                index, length = struct.unpack('!QI', read_exact(process.stdout, 12))
                if index == 2**64-1:
                    if length:
                        raise ValueError('Invalid end marker')
                    break
                if not previous < index < size*2048 or not 0 < length <= 1024*1024:
                    raise ValueError('Invalid snapshot block frame')
                data = zlib.decompress(read_exact(process.stdout, length))
                if len(data) != 512*1024:
                    raise ValueError('Invalid snapshot block length')
                previous = index
                pending.add(pool.submit(upload, index, data))
                count += 1
                if len(pending) >= 16:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for job in done:
                        job.result()
                if count % 100 == 0:
                    record['blocks'] = count; save()
            for job in pending:
                job.result()
        if process.wait() != 0:
            raise RuntimeError('Worker failed; see worker log')
        ebs.complete_snapshot(SnapshotId=snapshot, ChangedBlocksCount=count)
        record.update(status='COMPLETION_REQUESTED', blocks=count, uploaded_bytes=count*512*1024)
        save()
        return record
    except BaseException as exc:
        process.terminate(); process.wait()
        record.update(status='FAILED', blocks=count, error=str(exc)); save()
        raise
    finally:
        process.stdout.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--access', required=True)
    p.add_argument('--volume', required=True)
    p.add_argument('--size', type=int, required=True)
    p.add_argument('--region', required=True)
    p.add_argument('--batch', required=True)
    p.add_argument('--app', required=True)
    p.add_argument('--state', required=True)
    a = p.parse_args()
    ssh = json.loads(Path(a.access).read_text())['ssh_argv']
    client = boto3.client('ebs', region_name=a.region, config=Config(retries={'max_attempts':5},max_pool_connections=16))
    result = create_snapshot(client, ssh, a.volume, a.size, a.batch+' '+a.app,
                             [{'Key':'RefreshBatch','Value':a.batch},{'Key':'TurnKeyApp','Value':a.app}],a.state)
    print(json.dumps(result,indent=2))

if __name__ == '__main__':
    main()
