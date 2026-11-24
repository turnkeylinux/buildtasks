import copy
import gzip
import io
import json
from pathlib import Path
import runpy
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from test_ec2_refresh import ROOT, module


hotfix = module.hotfix
planner = runpy.run_path(str(ROOT / 'bin/prepare-1905-hub-regions'))
COMMIT = 'b' * 40
ACCOUNT = '123456789012'
REGION = 'us-west-2'
PINS = {name: {'version': version, 'sha256': f'{i:064x}', 'source_main': COMMIT}
        for i, (name, version) in enumerate([
            ('inithooks', '2.3.11'), ('turnkey-hub', '2.3.11'), ('confconsole', '2.2.9'), ('tklbam', '1.5.8'),
            ('hubdns', '1.5.1'), ('webmin-tklbam', '1.2.8'), ('webmin-turnkey', '1.2.8')])}


class RegionalInputTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)

        def asset(name, content=b'fixture'):
            target = self.state / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            return {'path': name, 'sha256': hotfix.sha(target), 'source_main': COMMIT}

        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode='w') as archive:
            archive.add(ROOT / 'patches/library-19.0.5', arcname=hotfix.REGIONAL_PATCH)
        with patch.object(hotfix, 'archive_patch', return_value=raw.getvalue()):
            bundle = hotfix.release_patch_1905(ROOT, COMMIT, PINS)
            self.assertEqual(bundle, hotfix.release_patch_1905(ROOT, COMMIT, dict(reversed(list(PINS.items())))))
        with tarfile.open(fileobj=io.BytesIO(bundle)) as archive:
            self.assertEqual(archive.extractfile(hotfix.REGIONAL_PATCH + '/conf/post-overlay').read(),
                             (ROOT / 'patches/library-19.0.5/conf/post-overlay').read_bytes())
        self.manifest = self.state / 'hotfix.json'
        self.data = {'release': '19.0.5', 'technical_release': '19.0.5.19', 'region': REGION,
                     'release_notes': 'Maintenance release.', 'packages': copy.deepcopy(PINS),
                     'sources': {key: COMMIT for key in ('release_main', 'common_main', 'buildtasks_main', 'controller_main')},
                     'shared_patch': asset(hotfix.REGIONAL_PATCH + '.tar.gz', gzip.compress(bundle, mtime=0)),
                     'aptconf_tag': asset('aptconf-tag'), 'profile_generator': asset('generate-tklbam-profile'),
                     'apps': {'core': {'source_identity': 'turnkey-core-19.0.4.3-trixie-amd64',
                                       'source_main': COMMIT, 'source_ami': 'ami-0123', 'source_snapshot': 'snap-0123',
                                       'identity_package': asset('identity.deb'), 'profile_conf': {'core': asset('conf/core')}}}}

    def load(self, data=None):
        self.manifest.write_text(json.dumps(data or self.data))
        return hotfix.load(self.manifest)

    def test_freezes_exact_pins_and_source_identity(self):
        valid = self.load()
        self.assertEqual(valid, self.data)
        self.assertEqual(hotfix.load(hotfix.freeze(self.manifest, self.state / 'frozen')), valid)
        self.data['packages']['confconsole']['sha256'] = 'f' * 64
        with self.assertRaisesRegex(ValueError, 'differs from exact release receipt'):
            self.load()

    def test_rejects_legacy_version_mixed_channel_region_or_source(self):
        valid = self.load()
        for channel, region in (('hub', 'us-east-1'), ('marketplace', REGION)):
            with self.subTest(channel=channel, region=region), self.assertRaisesRegex(ValueError, 'Hub batch'):
                module.verify_regional_scope(valid, channel, region)
        wrong = copy.deepcopy(self.data)
        wrong['technical_release'] = '19.0.5.1'
        with self.assertRaisesRegex(ValueError, 'EC2 hotfix identity'):
            self.load(wrong)
        wrong = copy.deepcopy(self.data)
        wrong['apps']['core']['source_identity'] = 'turnkey-core-19.0.4.2-trixie-amd64'
        with self.assertRaisesRegex(ValueError, 'expected 19.0.4 Hub build'):
            self.load(wrong)

    def test_marketplace_source_is_pinned_to_the_released_us_east_hub_image(self):
        data = copy.deepcopy(self.data)
        data.update(channel='marketplace', region='us-east-1', technical_release='19.0.5.20')
        data['apps']['core']['source_identity'] = 'turnkey-core-19.0.5.17-trixie-amd64'
        valid = self.load(data)
        module.verify_regional_scope(valid, 'marketplace', 'us-east-1')
        data['technical_release'] = '19.0.5.21'
        self.load(data)
        data['technical_release'] = '19.0.5.29'
        self.load(data)
        data['technical_release'] = '19.0.5.30'
        with self.assertRaisesRegex(ValueError, 'dedicated source region and identity'):
            self.load(data)
        data['technical_release'] = '19.0.5.20'
        with self.assertRaisesRegex(ValueError, 'matching'):
            module.verify_regional_scope(valid, 'hub', 'us-east-1')
        data['apps']['core']['source_identity'] = 'turnkey-core-19.0.3.12-trixie-amd64'
        with self.assertRaisesRegex(ValueError, 'Marketplace source identity'):
            self.load(data)
        data['apps']['core']['source_identity'] = 'turnkey-core-19.0.5.17-trixie-amd64'
        data['region'] = 'us-west-2'
        with self.assertRaisesRegex(ValueError, 'dedicated source region'):
            self.load(data)

    def test_marketplace_prepare_records_frozen_region_and_snapshot(self):
        from types import SimpleNamespace
        data = copy.deepcopy(self.data)
        data.update(channel='marketplace', region='us-east-1', technical_release='19.0.5.20')
        data['apps']['core']['source_identity'] = 'turnkey-core-19.0.5.17-trixie-amd64'
        manifest = self.manifest
        manifest.write_text(json.dumps(data))
        previous = self.state / 'seed'
        previous.mkdir()
        (previous / 'resources.json').write_text(json.dumps({'region': 'us-east-1', 'account': ACCOUNT,
            'subnet': 'subnet-test', 'worker_ami': 'ami-worker'}))
        delivery = {'Id': 'delivery-old', 'Instructions': {'Usage': 'instructions'}}
        plan = self.state / 'plan.json'
        plan.write_text(json.dumps([{'app': 'core', 'source_ami': 'ami-0123', 'product_id': 'product',
            'marketplace_regions': ['us-east-1'], 'old_version': '19.0.3', 'delivery': delivery}]))
        args = SimpleNamespace(from_batch=str(previous), state=str(self.state / 'prepared'), batch='test',
            apps='core', hotfix_manifest=str(manifest), plan_file=str(plan), cloudtask_root=None, workers=1,
            sandbox='existing', python2='/fixture/python2', cloudtask='/fixture/cloudtask', pylib='/fixture/pylib')
        sts, ec2, catalog = Mock(), Mock(), Mock()
        sts.get_caller_identity.return_value = {'Account': ACCOUNT}
        image = {'ImageId': 'ami-0123', 'OwnerId': ACCOUNT, 'State': 'available', 'Public': False,
            'Architecture': 'x86_64', 'RootDeviceName': '/dev/sda1',
            'BlockDeviceMappings': [{'DeviceName': '/dev/sda1', 'Ebs': {'SnapshotId': 'snap-0123'}}],
            'Tags': [{'Key': 'TurnKeyHubCatalog', 'Value': 'v19'}, {'Key': 'Appliance', 'Value': 'core'}]}
        ec2.describe_images.return_value = {'Images': [image]}
        ec2.describe_snapshots.return_value = {'Snapshots': [{'SnapshotId': 'snap-0123', 'OwnerId': ACCOUNT,
            'State': 'completed', 'Encrypted': False}]}
        ec2.import_key_pair.side_effect = RuntimeError('stop before paid allocation')
        catalog.describe_entity.return_value = {'DetailsDocument': {'Description': {'Visibility': 'Public'},
            'Versions': [{'VersionTitle': '19.0.3', 'DeliveryOptions': [delivery]}]}}
        session = Mock()
        session.client.side_effect = lambda name: {'sts': sts, 'ec2': ec2, 'marketplace-catalog': catalog}[name]
        def setup(command, **kwargs):
            if command[0] == 'ssh-keygen':
                target = Path(command[-1]); target.write_text('key'); target.with_suffix('.pub').write_text('public')
        with patch.object(module.boto3, 'Session', return_value=session), \
                patch.object(module.subprocess, 'run', side_effect=setup), \
                patch.object(module, 'verify_controller_source'), \
                patch.object(module, 'verify_regional_infrastructure', return_value={'AvailabilityZone': 'us-east-1a'}):
            with self.assertRaisesRegex(RuntimeError, 'stop before paid allocation'):
                module.prepare(args)
        row, = json.loads((self.state / 'prepared/plan.json').read_bytes())
        self.assertEqual((row['region'], row['source_snapshot']), ('us-east-1', 'snap-0123'))
        self.assertEqual(row['delivery'], delivery)
        ec2.run_instances.assert_not_called()

    def test_mounted_source_identity_is_checked_before_applying_patch(self):
        self.load()
        root = self.state / 'root'
        (root / 'etc/default').mkdir(parents=True)
        (root / 'etc/default/inithooks').write_text('RUN_FIRSTBOOT=true\n')
        (root / 'etc/turnkey_version').write_text('turnkey-core-19.0.4.2-trixie-amd64\n')
        with patch.object(hotfix, 'run') as run, self.assertRaisesRegex(ValueError, 'mounted root differs'):
            hotfix.install(root, self.manifest, 'core')
        run.assert_not_called()

    def test_receipt_verifies_applicable_installed_versions(self):
        mandatory = ('inithooks\t2.3.11\tinstall ok installed\nconfconsole\t2.2.9\tinstall ok installed\n'
                     'tklbam\t1.5.8\tinstall ok installed\n')
        self.assertEqual(hotfix.installed_1905_packages(PINS, mandatory),
                         {'inithooks': '2.3.11', 'confconsole': '2.2.9', 'tklbam': '1.5.8'})
        with_dns = mandatory + 'hubdns\t1.5.1\tinstall ok installed\n'
        self.assertEqual(hotfix.installed_1905_packages(PINS, with_dns)['hubdns'], '1.5.1')
        hub = mandatory + 'webmin\t2.660\tinstall ok installed\nturnkey-hub\t2.3.11\tinstall ok installed\n'
        for unsupported in (hub, mandatory.replace('2.2.9', '2.2.10'), mandatory.replace('1.5.8', '1.5.7'),
                            with_dns.replace('1.5.1', '1.5.0')):
            with self.assertRaisesRegex(ValueError, 'exact 19.0.5 package versions'):
                hotfix.installed_1905_packages(PINS, unsupported)

    def test_private_apt_transport_is_retained_and_binds_keyring_and_inrelease(self):
        inrelease = b'signed release metadata fixture'
        keyring = b'stock archive keyring fixture'
        path = self.state / hotfix.PRIVATE_APT_ARCHIVE
        with tarfile.open(path, 'w:gz') as archive:
            for name, body in [('repository/dists/trixie/InRelease', inrelease),
                               ('keyrings/tkl-archive-keyring.gpg', keyring)]:
                member = tarfile.TarInfo(name)
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))
        self.data['private_apt'] = {'path': path.name, 'sha256': hotfix.sha(path), 'bytes': path.stat().st_size,
                                    'keyring_sha256': module.hashlib.sha256(keyring).hexdigest(),
                                    'inrelease_sha256': module.hashlib.sha256(inrelease).hexdigest()}
        self.load()
        manifest = hotfix.freeze(self.manifest, self.state / 'frozen')
        root = self.state / 'root'
        stock = root / hotfix.PRIVATE_APT_KEYRING
        stock.parent.mkdir(parents=True)
        stock.write_bytes(keyring)
        staged = self.state / 'staged'
        hotfix.stage_private_apt(root, manifest, staged)
        self.assertEqual((staged / 'repository/dists/trixie/InRelease').read_bytes(), inrelease)
        stock.write_bytes(b'another keyring')
        with self.assertRaisesRegex(ValueError, 'stock APT keyring differs'):
            hotfix.stage_private_apt(root, manifest, staged)
        (manifest.parent / path.name).write_bytes(b'tampered transport')
        with self.assertRaisesRegex(ValueError, 'asset hash differs'):
            hotfix.load(manifest)


class RegionalSnapshotTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        refresh = module.Refresh.__new__(module.Refresh)
        self.refresh = refresh
        refresh.state = Path(directory.name)
        refresh.region = REGION
        refresh.batch = 'fixture-batch'
        refresh.resources = {'channel': 'hub', 'account': ACCOUNT}
        refresh.channel = 'hub'
        refresh.ec2 = Mock()
        refresh.snapshot_ec2 = Mock()
        refresh.volume = Mock(return_value={'State': 'available'})
        refresh.hotfix = {'release': '19.0.5'}
        self.ami = {'ImageId': 'ami-1234', 'OwnerId': ACCOUNT, 'State': 'available', 'Public': False,
                    'Architecture': 'x86_64', 'RootDeviceName': '/dev/xvda',
                    'BlockDeviceMappings': [{'DeviceName': '/dev/xvda', 'Ebs': {'SnapshotId': 'snap-1234'}}],
                    'Tags': [{'Key': 'TurnKeyHubCatalog', 'Value': 'v19'}, {'Key': 'Appliance', 'Value': 'core'}]}
        self.item = {'app': 'core', 'source_ami': 'ami-1234', 'volume': 'vol-dcba', 'snapshot': 'snap-dcba',
                     'original': self.ami, 'hotfix_manifest_sha256': 'a' * 64}
        self.proof = refresh.state / 'core-local-snapshot.json'

    def test_new_regional_snapshot_uses_sparse_export_and_resumes_completed_receipt(self):
        refresh = self.refresh
        refresh.ebs = Mock()
        refresh.collect_profile = Mock(return_value={'root_marker_sha256': 'a' * 64})
        refresh.ssh_arguments = Mock(return_value=['ssh', 'worker'])
        worker = {'id': 'i-worker', 'ip': '192.0.2.1'}
        refresh.volume = Mock(return_value={'State': 'available', 'Size': 10,
                                            'Attachments': [{'InstanceId': 'i-worker', 'State': 'attached'}]})
        result = {'snapshot': 'snap-sparse', 'source_volume': 'vol-dcba',
                  'volume_size': 10, 'status': 'COMPLETION_REQUESTED'}
        item = {key: value for key, value in self.item.items() if key != 'snapshot'}
        with patch.object(module.sparse, 'create_snapshot', return_value=result) as create:
            self.assertEqual(refresh.complete_patch({}, item, worker)['snapshot'], 'snap-sparse')
        create.assert_called_once()
        refresh.snapshot_ec2.create_snapshot.assert_not_called()

        sparse_path = refresh.state / 'core-sparse-snapshot.json'
        sparse_path.write_text(json.dumps(result))
        item.pop('snapshot')
        with patch.object(module.sparse, 'create_snapshot', return_value=result) as create:
            self.assertEqual(refresh.complete_patch({}, item, worker)['snapshot'], 'snap-sparse')
        create.assert_called_once()

        sparse_path.write_text(json.dumps({**result, 'status': 'STREAMING'}))
        item.pop('snapshot')
        with self.assertRaisesRegex(ValueError, 'streaming source binding differs'):
            refresh.complete_patch({}, item, worker)

    def test_rejects_wrong_root_or_owner(self):
        module.verify_hub_source(self.ami, 'core', 'snap-1234', ACCOUNT)
        for wrong in ({**self.ami, 'Public': True}, {**self.ami, 'OwnerId': 'foreign'},
                      {**self.ami, 'Tags': []}, {**self.ami, 'Architecture': 'arm64'}):
            with self.assertRaisesRegex(ValueError, 'outside the verified regional'):
                module.verify_hub_source(wrong, 'core', 'snap-1234', ACCOUNT)
        with self.assertRaisesRegex(ValueError, 'outside the verified regional'):
            module.verify_hub_source(self.ami, 'core', 'snap-badc', ACCOUNT)

    def test_lost_create_snapshot_response_recovers_without_second_request(self):
        refresh = self.refresh
        generated = {'SnapshotId': 'snap-dcba', 'OwnerId': ACCOUNT, 'VolumeId': 'vol-dcba',
                     'Tags': refresh.tags('core', 'release'), 'State': 'pending'}
        refresh.ec2.describe_snapshots.side_effect = [{'Snapshots': []}, {'Snapshots': [generated]}]
        refresh.snapshot_ec2.create_snapshot.side_effect = ConnectionError('lost response')
        with self.assertRaisesRegex(ConnectionError, 'lost response'):
            refresh.snapshot_local(self.item)
        self.assertEqual(json.loads(self.proof.read_text())['status'], 'REQUESTED')
        self.assertEqual(refresh.snapshot_local(self.item), generated['SnapshotId'])
        refresh.snapshot_ec2.create_snapshot.assert_called_once()
        proof = json.loads(self.proof.read_text())
        self.assertEqual((proof['region'], proof['status'], proof['snapshot']), (REGION, 'CREATED', 'snap-dcba'))
        self.proof.write_text(json.dumps({**proof, 'region': 'us-east-1'}))
        with self.assertRaisesRegex(ValueError, 'snapshot receipt differs'):
            refresh.snapshot_local(self.item)
        self.assertEqual(refresh.ec2.describe_snapshots.call_count, 2)

    def test_definitive_throttle_allows_snapshot_retry_in_same_batch(self):
        refresh = self.refresh
        refresh.ec2.describe_snapshots.return_value = {'Snapshots': []}
        refresh.snapshot_ec2.create_snapshot.side_effect = [ClientError({
            'Error': {'Code': 'RequestLimitExceeded'}, 'ResponseMetadata': {'HTTPStatusCode': 400},
        }, 'CreateSnapshot'), {'SnapshotId': 'snap-dcba'}]
        with self.assertRaisesRegex(ClientError, 'RequestLimitExceeded'):
            refresh.snapshot_local(self.item)
        proof = json.loads(self.proof.read_text())
        self.assertEqual((proof['status'], proof['error_code']), ('REJECTED', 'RequestLimitExceeded'))
        self.assertEqual(refresh.snapshot_local(self.item), 'snap-dcba')
        self.assertEqual(refresh.snapshot_ec2.create_snapshot.call_count, 2)
        self.assertEqual(refresh.ec2.describe_snapshots.call_count, 2)
        self.assertEqual(json.loads(self.proof.read_text())['status'], 'CREATED')

    def test_unclassified_error_leaves_snapshot_intent_pending(self):
        refresh = self.refresh
        refresh.ec2.describe_snapshots.return_value = {'Snapshots': []}
        refresh.snapshot_ec2.create_snapshot.side_effect = ClientError({
            'Error': {'Code': 'InternalError'}, 'ResponseMetadata': {'HTTPStatusCode': 500},
        }, 'CreateSnapshot')
        with self.assertRaisesRegex(ClientError, 'InternalError'):
            refresh.snapshot_local(self.item)
        self.assertEqual(json.loads(self.proof.read_text())['status'], 'REQUESTED')
        with patch.object(module, 'wait_until', side_effect=TimeoutError), self.assertRaises(TimeoutError):
            refresh.snapshot_local(self.item)
        refresh.snapshot_ec2.create_snapshot.assert_called_once()

    def test_register_recovers_exact_private_ami_only(self):
        refresh = self.refresh
        image = {**self.ami, 'ImageId': 'ami-dcba', 'Name': 'turnkey-core-19.0.5.19-hotfix-r1',
                 'BlockDeviceMappings': [{'DeviceName': '/dev/xvda', 'Ebs': {'SnapshotId': 'snap-dcba'}}],
                 'Tags': refresh.tags('core', 'release') + [{'Key': 'TurnKeyHubCatalog', 'Value': 'v19'}]}
        request = {key: image[key] for key in ('Name', 'Architecture', 'RootDeviceName')}
        refresh.ec2.describe_images.return_value = {'Images': [image]}
        self.assertEqual(refresh.register_regional_ami(self.item, request), 'ami-dcba')
        self.assertEqual(refresh.register_regional_ami(self.item, request), 'ami-dcba')
        refresh.ec2.register_image.assert_not_called()
        image['BlockDeviceMappings'][0]['Ebs']['SnapshotId'] = 'snap-badc'
        with self.assertRaisesRegex(ValueError, 'outside the exact regional'):
            refresh.register_regional_ami(self.item, request)

    def test_marketplace_registration_rejects_hub_catalog_tag(self):
        refresh = self.refresh
        refresh.channel = 'marketplace'
        image = {**self.ami, 'ImageId': 'ami-dcba', 'Name': 'turnkey-core-19.0.5.20-hotfix-r1',
                 'BlockDeviceMappings': [{'DeviceName': '/dev/xvda', 'Ebs': {'SnapshotId': 'snap-dcba'}}],
                 'Tags': refresh.tags('core', 'release') + [{'Key': 'TurnKeyHubCatalog', 'Value': 'v19'}]}
        request = {key: image[key] for key in ('Name', 'Architecture', 'RootDeviceName')}
        refresh.ec2.describe_images.return_value = {'Images': [image]}
        with self.assertRaisesRegex(ValueError, 'must not be tagged'):
            refresh.register_regional_ami(self.item, request)
        image['Tags'].pop()
        self.assertEqual(refresh.register_regional_ami(self.item, request), 'ami-dcba')

    def test_marketplace_candidate_never_copies_hub_customer_grants(self):
        refresh = self.refresh
        refresh.channel = 'marketplace'
        refresh.ec2.describe_image_attribute.return_value = {'LaunchPermissions': []}
        proof = refresh.verify_regional_launch_grants({**self.item, 'ami': 'ami-dcba'})
        self.assertTrue(proof['marketplace_private'])
        refresh.ec2.modify_image_attribute.assert_not_called()
        self.assertEqual(refresh.ec2.describe_image_attribute.call_count, 1)
        refresh.ec2.describe_image_attribute.return_value = {'LaunchPermissions': [{'UserId': '123456789012'}]}
        with self.assertRaisesRegex(ValueError, 'must not inherit'):
            refresh.verify_regional_launch_grants({**self.item, 'ami': 'ami-dcba'})
        refresh.ec2.modify_image_attribute.assert_not_called()

    def test_launch_permissions_preserve_private_grants_and_have_readback(self):
        refresh = self.refresh
        grant = {'UserId': '012345678901'}
        refresh.ec2.describe_image_attribute.side_effect = [{'LaunchPermissions': [grant]},
                                                            {'LaunchPermissions': []},
                                                            {'LaunchPermissions': [grant]}]
        proof = refresh.verify_regional_launch_grants({**self.item, 'ami': 'ami-dcba'})
        self.assertEqual(proof['preserved_grant_count'], 1)
        refresh.ec2.modify_image_attribute.assert_called_once_with(ImageId='ami-dcba', LaunchPermission={'Add': [grant]})

    def test_launch_permissions_reject_unexpected_principals_before_changes(self):
        refresh = self.refresh
        grant = {'UserId': '012345678901'}
        for unexpected in ({'UserId': '123456789012'},
                           {'OrganizationArn': 'arn:aws:organizations::123456789012:organization/o-test'},
                           {'OrganizationalUnitArn': 'arn:aws:organizations::123456789012:ou/o-test/ou-test-unit'},
                           {'Group': 'all'}):
            with self.subTest(unexpected=unexpected):
                refresh.ec2.describe_image_attribute.side_effect = [
                    {'LaunchPermissions': [grant]}, {'LaunchPermissions': [unexpected]}]
                with self.assertRaisesRegex(ValueError, 'unexpected private launch grants|must be private'):
                    refresh.verify_regional_launch_grants({**self.item, 'ami': 'ami-dcba'})
                refresh.ec2.modify_image_attribute.assert_not_called()

    def test_launch_permissions_reject_unexpected_principals_at_readback(self):
        refresh = self.refresh
        grant, unexpected = {'UserId': '012345678901'}, {'UserId': '123456789012'}
        refresh.ec2.describe_image_attribute.side_effect = [{'LaunchPermissions': [grant]},
                                                            {'LaunchPermissions': []},
                                                            {'LaunchPermissions': [grant, unexpected]}]
        with self.assertRaisesRegex(ValueError, 'unexpected private launch grants'):
            refresh.verify_regional_launch_grants({**self.item, 'ami': 'ami-dcba'})
        refresh.ec2.modify_image_attribute.assert_called_once_with(ImageId='ami-dcba', LaunchPermission={'Add': [grant]})

    def test_profile_receipt_waits_and_checks_public_endpoint(self):
        path = self.refresh.state / 'publication.json'
        path.write_text('{}')
        self.refresh.args = SimpleNamespace(profile_publications=path)
        identity = 'turnkey-core-19.0.5.19-trixie-amd64'
        item = {**self.item, 'profile': {'identity': identity, 'profile_sha256': 'f' * 64}}
        self.assertFalse(self.refresh.profile_published(item))
        entry = {**item['profile'], 'public_readback_sha256': 'f' * 64, 'url': 'https://example.org'}
        path.write_text(json.dumps({'core': entry}))
        with self.assertRaisesRegex(ValueError, 'different public endpoint'):
            self.refresh.profile_published(item)
        entry['url'] = 'https://hub.turnkeylinux.org/api/backup/archive/?profile_id=' + identity
        path.write_text(json.dumps({'core': entry}))
        self.assertTrue(self.refresh.profile_published(item))


class PredecessorInventoryTest(unittest.TestCase):
    def test_requires_verified_exact_catalog_coverage(self):
        entries = [{'region': region, 'app': 'core', 'ami': f'ami-{i:017x}', 'verified': True,
                    'root_snapshot': f'snap-{i:017x}'} for i, region in enumerate(planner['REGIONS'])]
        inventory = {'verified_utc': '2026-11-22T04:55:34Z', 'images': entries}
        catalog = {'schema': 'turnkey-hub-v19-ami-manifest-v1', 'images': [
            {'region': row['region'], 'appliance': row['app'], 'ami_id': row['ami']} for row in entries]}
        select = planner['predecessor_inventory']
        self.assertEqual(len(select(inventory, catalog, ['core'])), 10)
        entries[3]['verified'] = False
        with self.assertRaisesRegex(ValueError, 'differs from the verified catalog'):
            select(inventory, catalog, ['core'])
        entries.pop()
        with self.assertRaisesRegex(ValueError, 'one verified catalog binding'):
            select(inventory, catalog, ['core'])
