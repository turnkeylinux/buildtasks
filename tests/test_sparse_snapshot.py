import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

spec = importlib.util.spec_from_file_location('sparse_snapshot', Path(__file__).resolve().parents[1]/'bin/ec2-sparse-snapshot.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SparseSnapshotTest(unittest.TestCase):
    def test_volume_discovery_waits_for_the_exact_nvme_serial(self):
        clock = Mock()
        clock.monotonic.side_effect = [0, 1, 2]
        runner = Mock()
        runner.check_output.side_effect = [
            '/dev/nvme0n1 volother\n',
            '/dev/nvme0n1 volother\n/dev/nvme1n1 vol0123\n',
        ]
        namespace = {'time':clock, 'subprocess':runner}
        exec(module.DEVICE_WAIT, namespace)
        self.assertEqual(namespace['find_volume_device']('vol-0123', timeout=10), '/dev/nvme1n1')
        clock.sleep.assert_called_once_with(1)
        for script in (module.WORKER, module.REGIONAL_WORKER):
            compile(script, '<worker>', 'exec')
            self.assertIn('path=find_volume_device(volume)', script)

    def test_volume_discovery_times_out_without_a_matching_serial(self):
        clock = Mock()
        clock.monotonic.side_effect = [0, 0, 2]
        runner = Mock()
        runner.check_output.return_value = '/dev/nvme0n1 volother\n'
        namespace = {'time':clock, 'subprocess':runner}
        exec(module.DEVICE_WAIT, namespace)
        with self.assertRaisesRegex(RuntimeError, 'Timed out waiting'):
            namespace['find_volume_device']('vol-0123', timeout=1)
        clock.sleep.assert_called_once_with(1)

    def test_volume_discovery_rejects_duplicate_serials_immediately(self):
        clock = Mock()
        clock.monotonic.return_value = 0
        runner = Mock()
        runner.check_output.return_value = '/dev/nvme1n1 vol0123\n/dev/nvme2n1 vol0123\n'
        namespace = {'time':clock, 'subprocess':runner}
        exec(module.DEVICE_WAIT, namespace)
        with self.assertRaisesRegex(RuntimeError, 'Multiple block devices'):
            namespace['find_volume_device']('vol-0123')
        clock.sleep.assert_not_called()

    def test_regional_signing_binds_snapshot_index_checksum_and_expiry(self):
        ebs = Mock()
        ebs.generate_presigned_url.return_value = 'https://example.test/signed'
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        urls, previous = module.sign_batch(ebs, 'snap-new', [{'index': 3, 'checksum': checksum}], -1, 2048)
        self.assertEqual((urls, previous), (['https://example.test/signed'], 3))
        call = ebs.generate_presigned_url.call_args
        self.assertEqual(call.args, ('put_snapshot_block',))
        self.assertEqual(call.kwargs['Params']['SnapshotId'], 'snap-new')
        self.assertEqual(call.kwargs['Params']['BlockIndex'], 3)
        self.assertEqual(call.kwargs['Params']['Checksum'], checksum)
        self.assertEqual(call.kwargs['ExpiresIn'], 300)
        for bad in ([{'index': 3, 'checksum': checksum}], [{'index': 4, 'checksum': 'bad'}]):
            with self.assertRaises(ValueError):
                module.sign_batch(ebs, 'snap-new', bad, 3, 2048)

    def test_regional_stream_requires_full_scan_before_completion(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        messages = [json.dumps({'disk_blocks':2048, 'source_disk_sha256':'a'*64}),
                    json.dumps({'blocks':[{'index':3, 'checksum':checksum}]}),
                    json.dumps({'done':1, 'disk_blocks':2048, 'source_disk_sha256':'a'*64})]
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO('\n'.join(messages)+'\n'))
        process.wait.return_value = 0
        process.poll.return_value = 0
        ebs = Mock()
        ebs.generate_presigned_url.return_value = 'https://example.test/signed'
        with tempfile.TemporaryDirectory() as directory, patch.object(module.subprocess, 'Popen', return_value=process):
            self.assertEqual(module.regional_stream(ebs, ['ssh','worker'], 'vol-123', 1, 'snap-new',
                                                    Path(directory)/'worker.log'),
                             {'entries':[{'index':3, 'checksum':checksum}], 'source_disk_sha256':'a'*64,
                              'source_block_count':2048})
        ebs.generate_presigned_url.assert_called_once()

    def test_lost_completion_response_recovers_same_completed_snapshot(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        entries = [{'index': 3, 'checksum': checksum}]
        aggregate = base64.b64encode(hashlib.sha256(base64.b64decode(checksum)).digest()).decode()
        metadata = (json.dumps(entries[0], sort_keys=True, separators=(',', ':'))+'\n').encode()
        record = {'snapshot':'snap-new', 'source_volume':'vol-123', 'volume_size':1, 'description':'batch core',
                  'tags':[{'Key':'RefreshBatch','Value':'batch'}], 'status':'COMPLETING', 'blocks':1,
                  'entries':entries, 'aggregate_checksum':aggregate, 'aggregate_sha256':aggregate,
                  'source_disk_sha256':'a'*64, 'source_block_count':2048, 'nonzero_block_count':1,
                  'index_path':'state.indices', 'index_sha256':hashlib.sha256(b'3\n').hexdigest(),
                  'metadata_path':'state.jsonl', 'metadata_sha256':hashlib.sha256(metadata).hexdigest()}
        ebs = Mock()
        ebs.complete_snapshot.side_effect = ConnectionError('lost response')
        ec2 = Mock()
        snapshot = {'State':'pending', 'VolumeSize':1, 'Description':'batch core', 'Tags':record['tags']}
        ec2.describe_snapshots.return_value = {'Snapshots':[snapshot]}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'
            state.write_text(json.dumps(record))
            state.with_suffix('.indices').write_bytes(b'3\n')
            state.with_suffix('.jsonl').write_bytes(metadata)
            with self.assertRaisesRegex(ConnectionError, 'lost response'):
                module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', record['tags'], state,
                                       regional_upload=True, ec2=ec2)
            self.assertEqual(json.loads(state.read_text())['status'], 'COMPLETING')
            snapshot['State'] = 'completed'
            ebs.list_snapshot_blocks.return_value = {'Blocks':[{'BlockIndex':3}]}
            got = module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', record['tags'], state,
                                         regional_upload=True, ec2=ec2)
            self.assertEqual(got['status'], 'COMPLETION_REQUESTED')
            with self.assertRaisesRegex(ValueError, 'source binding'):
                module.create_snapshot(ebs, ['ssh'], 'vol-other', 1, 'batch core', record['tags'], state,
                                       regional_upload=True, ec2=ec2)
        ebs.start_snapshot.assert_not_called()
        ebs.complete_snapshot.assert_called_once_with(SnapshotId='snap-new', ChangedBlocksCount=1,
            Checksum=aggregate, ChecksumAlgorithm='SHA256', ChecksumAggregationMethod='LINEAR')

    def test_completion_rejects_wrong_provider_index_inventory(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        metadata = (json.dumps({'index':3,'checksum':checksum}, sort_keys=True, separators=(',', ':'))+'\n').encode()
        record = {'snapshot':'snap-new', 'source_volume':'vol-123', 'volume_size':1, 'description':'batch core',
                  'tags':[], 'status':'COMPLETING', 'blocks':1, 'entries':[{'index':3,'checksum':checksum}],
                  'aggregate_checksum':base64.b64encode(hashlib.sha256(base64.b64decode(checksum)).digest()).decode(),
                  'aggregate_sha256':base64.b64encode(hashlib.sha256(base64.b64decode(checksum)).digest()).decode(),
                  'source_disk_sha256':'a'*64, 'source_block_count':2048, 'nonzero_block_count':1,
                  'index_path':'state.indices', 'index_sha256':hashlib.sha256(b'3\n').hexdigest(),
                  'metadata_path':'state.jsonl', 'metadata_sha256':hashlib.sha256(metadata).hexdigest()}
        ebs = Mock()
        ebs.list_snapshot_blocks.return_value = {'Blocks':[{'BlockIndex':4}]}
        ec2 = Mock()
        ec2.describe_snapshots.return_value = {'Snapshots':[{'State':'completed', 'VolumeSize':1,
                                                             'Description':'batch core', 'Tags':[]}]}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'
            state.write_text(json.dumps(record))
            state.with_suffix('.indices').write_bytes(b'3\n')
            state.with_suffix('.jsonl').write_bytes(metadata)
            with self.assertRaisesRegex(ValueError, 'index inventory differs'):
                module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                       regional_upload=True, ec2=ec2)

    def test_lost_completion_waits_for_pending_snapshot_before_repeating(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        entry = {'index':3,'checksum':checksum}
        metadata = (json.dumps(entry, sort_keys=True, separators=(',', ':'))+'\n').encode()
        aggregate = base64.b64encode(hashlib.sha256(base64.b64decode(checksum)).digest()).decode()
        record = {'snapshot':'snap-new', 'source_volume':'vol-123', 'volume_size':1, 'description':'batch core',
                  'tags':[], 'status':'COMPLETING', 'blocks':1, 'entries':[entry], 'completion_attempted_at':1,
                  'aggregate_checksum':aggregate, 'aggregate_sha256':aggregate,
                  'source_disk_sha256':'a'*64, 'source_block_count':2048, 'nonzero_block_count':1,
                  'index_path':'state.indices', 'index_sha256':hashlib.sha256(b'3\n').hexdigest(),
                  'metadata_path':'state.jsonl', 'metadata_sha256':hashlib.sha256(metadata).hexdigest()}
        ebs = Mock()
        ebs.list_snapshot_blocks.return_value = {'Blocks':[{'BlockIndex':3}]}
        ec2 = Mock()
        pending = {'State':'pending', 'VolumeSize':1, 'Description':'batch core', 'Tags':[]}
        completed = {**pending, 'State':'completed'}
        ec2.describe_snapshots.side_effect = [{'Snapshots':[pending]}, {'Snapshots':[pending]},
                                               {'Snapshots':[completed]}, {'Snapshots':[completed]}]
        with tempfile.TemporaryDirectory() as directory, patch.object(module.time, 'sleep'):
            state = Path(directory)/'state.json'
            state.write_text(json.dumps(record))
            state.with_suffix('.indices').write_bytes(b'3\n')
            state.with_suffix('.jsonl').write_bytes(metadata)
            result = module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                            regional_upload=True, ec2=ec2)
        self.assertEqual(result['status'], 'COMPLETION_REQUESTED')
        ebs.complete_snapshot.assert_not_called()

    def test_interrupted_stream_rescans_same_snapshot_and_rejects_changed_disk(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        entries = [{'index':3, 'checksum':checksum}]
        ebs = Mock()
        ebs.start_snapshot.return_value = {'SnapshotId':'snap-new'}
        ec2 = Mock()
        ec2.describe_snapshots.return_value = {'Snapshots':[{'State':'pending', 'VolumeSize':1,
                                                             'Description':'batch core', 'Tags':[]}]}
        def interrupted(ebs, ssh, volume, size, snapshot, log, checkpoint, source_checkpoint):
            source_checkpoint('a'*64)
            checkpoint([], entries)
            raise ConnectionError('ssh lost')
        def completed(ebs, ssh, volume, size, snapshot, log, checkpoint, source_checkpoint):
            source_checkpoint('a'*64)
            checkpoint([], entries)
            return {'entries':entries, 'source_disk_sha256':'a'*64, 'source_block_count':2048}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'
            with patch.object(module, 'regional_stream', side_effect=interrupted):
                with self.assertRaisesRegex(ConnectionError, 'ssh lost'):
                    module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                           regional_upload=True, ec2=ec2, source_binding={'source':'snap-old'})
            prior = json.loads(state.read_text())
            self.assertEqual((prior['status'], prior['entries']), ('STREAMING', entries))
            def changed(ebs, ssh, volume, size, snapshot, log, checkpoint, source_checkpoint):
                source_checkpoint('b'*64)
            with patch.object(module.time, 'sleep'), patch.object(module, 'regional_stream', side_effect=changed):
                with self.assertRaisesRegex(ValueError, 'source disk changed'):
                    module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                           regional_upload=True, ec2=ec2, source_binding={'source':'snap-old'})
            def changed_block(ebs, ssh, volume, size, snapshot, log, checkpoint, source_checkpoint):
                source_checkpoint('a'*64)
                checkpoint([], [{'index':3, 'checksum':base64.b64encode(bytes(32)).decode()}])
            with patch.object(module.time, 'sleep'), patch.object(module, 'regional_stream', side_effect=changed_block):
                with self.assertRaisesRegex(ValueError, 'source changed'):
                    module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                           regional_upload=True, ec2=ec2, source_binding={'source':'snap-old'})
            with patch.object(module.time, 'sleep') as delay, patch.object(module, 'regional_stream', side_effect=completed), \
                 patch.object(module, 'finish_regional', side_effect=lambda *args: args[3]):
                got = module.create_snapshot(ebs, ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                             regional_upload=True, ec2=ec2, source_binding={'source':'snap-old'})
                delay.assert_called()
            self.assertEqual((got['snapshot'], got['status']), ('snap-new', 'COMPLETING'))
            ebs.start_snapshot.assert_called_once()

    def test_completed_snapshot_readback_rejects_changed_metadata_file(self):
        checksum = base64.b64encode(hashlib.sha256(b'block').digest()).decode()
        record = {'snapshot':'snap-new', 'source_volume':'vol-123', 'volume_size':1, 'description':'batch core',
                  'tags':[], 'status':'COMPLETING', 'blocks':1, 'entries':[{'index':3,'checksum':checksum}],
                  'aggregate_checksum':base64.b64encode(hashlib.sha256(base64.b64decode(checksum)).digest()).decode(),
                  'source_disk_sha256':'a'*64, 'source_block_count':2048, 'nonzero_block_count':1,
                  'index_path':'state.indices', 'index_sha256':hashlib.sha256(b'3\n').hexdigest(),
                  'metadata_path':'state.jsonl', 'metadata_sha256':'0'*64}
        record['aggregate_sha256'] = record['aggregate_checksum']
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'
            state.write_text(json.dumps(record))
            state.with_suffix('.indices').write_bytes(b'3\n')
            state.with_suffix('.jsonl').write_bytes(b'tampered\n')
            with self.assertRaisesRegex(ValueError, 'metadata evidence differs'):
                module.create_snapshot(Mock(), ['ssh'], 'vol-123', 1, 'batch core', [], state,
                                       regional_upload=True, ec2=Mock())

    def test_snapshot_preserves_block_indexes_and_checksums_across_zero_gaps(self):
        blocks = [(1, b'a'*(512*1024)), (9, b'b'*(512*1024))]
        stream = b''
        for index, data in blocks:
            packed = zlib.compress(data)
            stream += struct.pack('!QI', index, len(packed)) + packed
        stream += struct.pack('!QI', 2**64-1, 0)
        process = Mock(stdout=io.BytesIO(stream))
        process.wait.return_value = 0
        ebs = Mock(); ebs.start_snapshot.return_value = {'SnapshotId':'snap-new'}
        with tempfile.TemporaryDirectory() as directory, patch.object(module.subprocess, 'Popen', return_value=process):
            result = module.create_snapshot(ebs, ['ssh','worker'], 'vol-123', 1, 'test', [], Path(directory)/'state.json')
        self.assertEqual(result['uploaded_bytes'], 2*512*1024)
        calls = sorted((c.kwargs for c in ebs.put_snapshot_block.call_args_list), key=lambda c:c['BlockIndex'])
        self.assertEqual([c['BlockIndex'] for c in calls], [1,9])
        for call, (_, data) in zip(calls, blocks):
            self.assertEqual(call['BlockData'], data)
            self.assertEqual(call['Checksum'], base64.b64encode(hashlib.sha256(data).digest()).decode())
        ebs.complete_snapshot.assert_called_once_with(SnapshotId='snap-new', ChangedBlocksCount=2)
        self.assertNotIn('ParentSnapshotId', ebs.start_snapshot.call_args.kwargs)

    def test_truncated_stream_never_completes_a_snapshot(self):
        process = Mock(stdout=io.BytesIO(struct.pack('!QI', 1, 200)+b'short'))
        ebs = Mock(); ebs.start_snapshot.return_value = {'SnapshotId':'snap-new'}
        with tempfile.TemporaryDirectory() as directory, patch.object(module.subprocess, 'Popen', return_value=process):
            with self.assertRaisesRegex(RuntimeError, 'ended prematurely'):
                module.create_snapshot(ebs, ['ssh','worker'], 'vol-123', 1, 'test', [], Path(directory)/'state.json')
        ebs.complete_snapshot.assert_not_called()
        process.terminate.assert_called_once()

    def test_existing_state_prevents_duplicate_snapshot_allocation(self):
        ebs = Mock()
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'; state.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'state already exists'):
                module.create_snapshot(ebs, ['ssh','worker'], 'vol-123', 1, 'test', [], state)
        ebs.start_snapshot.assert_not_called()

    def test_start_snapshot_uses_stable_token_after_lost_response(self):
        ebs = Mock()
        ebs.start_snapshot.side_effect = ConnectionError('response lost')
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)/'state.json'
            for _ in range(2):
                with self.assertRaisesRegex(ConnectionError, 'response lost'):
                    module.create_snapshot(ebs, ['ssh','worker'], 'vol-123', 1, 'batch app', [], state)
        calls = ebs.start_snapshot.call_args_list
        self.assertEqual(calls[0].kwargs['ClientToken'], calls[1].kwargs['ClientToken'])
