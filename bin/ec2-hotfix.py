#!/usr/bin/env python3
"""Apply frozen signed-package inputs and generate a pristine EC2 profile."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import tarfile

PACKAGES = {'inithooks', 'turnkey-hub', 'tklbam', 'confconsole', 'webmin-tklbam'}
FLOORS = {'hubdns', 'hubclient', 'webmin', 'sudo'}
PIN_PATH = 'library-19.0-hotfix/conf/packages.json'
REGIONAL_RELEASE = '19.0.5'
REGIONAL_PATCH = 'library-19.0.5'
REGIONAL_PIN_PATH = REGIONAL_PATCH + '/conf/packages.json'
REGIONAL_PACKAGES = {'inithooks', 'turnkey-hub', 'confconsole', 'tklbam', 'hubdns', 'webmin-tklbam', 'webmin-turnkey'}
PRIVATE_APT_ARCHIVE = 'candidate-apt.tar.gz'
PRIVATE_APT_KEYRING = Path('usr/share/keyrings/tkl-archive-keyring.gpg')


def committed_patch(repo, revision):
    return archive_patch(repo, revision, 'library-19.0-hotfix')


def archive_patch(repo, revision, name):
    git = ['git', '-C', str(repo)]
    epoch = subprocess.check_output([*git, 'show', '-s', '--format=%ct', revision]).decode().strip()
    return subprocess.check_output([*git, 'archive', '--format=tar', '--mtime=@' + epoch,
        '--prefix=' + name + '/', revision + ':patches/' + name])


def exact_1905_pins(packages):
    require(set(packages) == REGIONAL_PACKAGES, 'incomplete 19.0.5 package set')
    pins = {name: {key: row[key] for key in ('version', 'sha256')} for name, row in packages.items()}
    for pin in pins.values():
        require(re.fullmatch(r'[0-9][a-zA-Z0-9.+:~\-]*', pin['version']) and
                not re.search(r'(?i)(?:\+|[.-])qa', pin['version']) and
                re.fullmatch(r'[0-9a-f]{64}', pin['sha256']), 'invalid 19.0.5 package version or SHA-256')
    for first, second in (('inithooks', 'turnkey-hub'), ('webmin-tklbam', 'webmin-turnkey')):
        require(pins[first]['version'] == pins[second]['version'], 'mismatched 19.0.5 package pair')
    return pins


def release_patch_1905(repo, revision, packages):
    """Return the committed incremental patch with exact signed APT pins."""
    pins = exact_1905_pins(packages)
    output = io.BytesIO()
    raw = archive_patch(repo, revision, REGIONAL_PATCH)
    with tarfile.open(fileobj=io.BytesIO(raw)) as source, tarfile.open(fileobj=output, mode='w') as target:
        rules = json.load(source.extractfile(REGIONAL_PIN_PATH))
        require(set(rules) == set(pins), 'committed 19.0.5 patch package set differs')
        body = (json.dumps({name: {**rule, **pins[name]} for name, rule in rules.items()},
                           sort_keys=True, indent=2) + '\n').encode()
        for member in source:
            if member.name == REGIONAL_PIN_PATH:
                member.size = len(body)
                target.addfile(member, io.BytesIO(body))
            else:
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
    return output.getvalue()


def installed_1905_packages(packages, listing):
    """Verify the final package inventory and return applicable release packages."""
    installed = {}
    for line in listing.splitlines():
        name, version, status = line.split('\t')
        if status == 'install ok installed':
            installed[name] = version
    expected = {'inithooks', 'confconsole', 'tklbam'} | (set(installed) & REGIONAL_PACKAGES)
    if {'webmin', 'turnkey-hub'} <= set(installed):
        expected.update(('webmin-tklbam', 'webmin-turnkey'))
    versions = {name: packages[name]['version'] for name in sorted(expected)}
    require(all(installed.get(name) == version for name, version in versions.items()),
            'pristine root differs from the exact 19.0.5 package versions')
    return versions


def patch_with_resolved_packages(raw, pins):
    """Keep the committed payload and replace only its package manifest."""
    require(set(pins) == PACKAGES | FLOORS, 'incomplete resolved package set')
    for pin in pins.values():
        require(set(pin) == {'version', 'sha256', 'minimum'} and pin['minimum'] is False
                and re.fullmatch(r'[0-9][a-zA-Z0-9.+:~\-]*', pin['version'])
                and not re.search(r'(?i)(?:\+|[.-])qa', pin['version'])
                and re.fullmatch(r'[0-9a-f]{64}', pin['sha256']), 'invalid resolved package')
    require(pins['inithooks']['version'] == pins['turnkey-hub']['version'], 'mismatched Inithooks packages')
    body = (json.dumps(pins, sort_keys=True, indent=2) + '\n').encode()
    output = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(raw)) as source, tarfile.open(fileobj=output, mode='w') as target:
        for member in source:
            if member.name == PIN_PATH:
                member.size = len(body)
                target.addfile(member, io.BytesIO(body))
            else:
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
    return output.getvalue()


def sha(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def assets(data):
    yield data['shared_patch']
    yield data['profile_generator']
    yield data['aptconf_tag']
    for row in data['apps'].values():
        yield row['identity_package']
        yield from row['profile_conf'].values()
        yield from row.get('overlay', [])


def asset_path(base, item):
    relative = Path(item['path'])
    require(relative.as_posix() not in ('hotfix.json', 'ec2-hotfix.py'), 'reserved hotfix asset path')
    require(not relative.is_absolute() and '..' not in relative.parts, 'asset path must be relative')
    path = (base / relative).resolve()
    require(path.is_relative_to(base.resolve()) and path.is_file(), 'missing or escaped hotfix asset')
    require(sha(path) == item['sha256'], 'hotfix asset hash differs: ' + item['path'])
    return path


def private_apt_archive(base, info):
    require(info.get('path') == PRIVATE_APT_ARCHIVE and set(info) == {
        'path', 'sha256', 'bytes', 'keyring_sha256', 'inrelease_sha256',
    }, 'invalid private APT transport metadata')
    require(all(re.fullmatch(r'[0-9a-f]{64}', info[key])
                for key in ('sha256', 'keyring_sha256', 'inrelease_sha256')), 'invalid private APT transport hash')
    archive = asset_path(base, info)
    require(archive.stat().st_size == info['bytes'], 'private APT transport size differs')
    return archive


def stage_private_apt(root, manifest, destination):
    manifest = Path(manifest).resolve()
    info = json.loads(manifest.read_bytes())['private_apt']
    archive_path = private_apt_archive(manifest.parent, info)
    keyring = Path(root) / PRIVATE_APT_KEYRING
    require(sha(keyring) == info['keyring_sha256'], 'stock APT keyring differs from the private receipt')
    destination = Path(destination)
    with tarfile.open(archive_path, 'r:gz') as archive:
        seen = set()
        for member in archive.getmembers():
            name = Path(member.name)
            require(name not in seen and not name.is_absolute() and '..' not in name.parts and name.parts and
                    name.parts[0] in ('repository', 'keyrings') and (member.isfile() or member.isdir()),
                    'unexpected private APT archive member')
            seen.add(name)
        archive.extractall(destination, filter='data')
    require(sha(destination / 'keyrings' / keyring.name) == info['keyring_sha256'],
            'private APT transport keyring differs')
    require(sha(destination / 'repository/dists/trixie/InRelease') == info['inrelease_sha256'],
            'private APT InRelease differs')


def load(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text())
    technical = data.get('technical_release')
    release = data['release']
    regional = release == REGIONAL_RELEASE
    build = re.fullmatch(re.escape(release) + r'\.([1-9][0-9]*)', technical) if isinstance(technical, str) else None
    require(build and (release == '19.0.4' or (release == '19.0.3' and int(build.group(1)) >= 12)
                       or (regional and int(build.group(1)) >= 10)),
            'unexpected EC2 hotfix identity')
    require(data.get('release_notes', '').strip(), 'release notes are required')
    if regional:
        require(re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+', data.get('region', '')), 'missing regional hotfix region')
        require(not data.get('minimum_packages'), 'regional hotfix requires exact packages')
        exact = exact_1905_pins(data['packages'])
    else:
        require(set(data['packages']) == PACKAGES and set(data['minimum_packages']) == FLOORS, 'incomplete package baseline')
    commits = list(data['sources'].values())
    require({'release_main', 'buildtasks_main', 'common_main', 'controller_main'} <= set(data['sources']), 'missing source main revisions')
    for name, item in data['packages'].items():
        require(item['version'] and 'qa' not in item['version'].lower(), 'private package version')
        require(re.fullmatch('[0-9a-f]{64}', item['sha256']), 'invalid package hash')
        commits.append(item['source_main'])
    for app, row in data['apps'].items():
        require(re.fullmatch('[a-z0-9][a-z0-9-]*', app), 'invalid app')
        require(re.fullmatch('ami-[a-f0-9]+', row['source_ami']), 'missing frozen source AMI')
        require(re.fullmatch('snap-[a-f0-9]+', row['source_snapshot']), 'missing frozen source snapshot')
        if regional:
            channel = data.get('channel', 'hub')
            require(channel in ('hub', 'marketplace'), 'invalid 19.0.5 channel')
            if channel == 'marketplace':
                require(data.get('region') == 'us-east-1' and re.fullmatch(r'19\.0\.5\.2[0-9]', technical),
                        'Marketplace images require the dedicated source region and identity')
                expected = f'turnkey-{app}-19.0.5.17-trixie-amd64'
                require(row.get('source_identity') == expected, 'Marketplace source identity must match the released US East Hub build')
            else:
                require(row.get('source_identity') == f'turnkey-{app}-19.0.4.3-trixie-amd64',
                        'regional source identity must be the expected 19.0.4 Hub build')
        commits.append(row['source_main'])
        require('core' in row['profile_conf'] and (app == 'core' or app in row['profile_conf']), 'missing canonical profile configuration')
        for name in row['profile_conf']:
            require(name in ('core', app) or (name.startswith('hooks/' + app + '/') and '..' not in Path(name).parts), 'unexpected profile configuration member')
            if name.startswith('hooks/'):
                require(isinstance(row['profile_conf'][name].get('mode'), int), 'hook mode must be preserved explicitly')
        for overlay in row.get('overlay', []):
            require(overlay['target'].startswith('/') and '..' not in Path(overlay['target']).parts, 'unsafe overlay target')
            require(isinstance(overlay['previous_sha256'], list), 'overlay requires accepted previous hashes')
    require(all(re.fullmatch('[0-9a-f]{40}', commit) for commit in commits), 'invalid committed main identity')
    require(data['shared_patch']['source_main'] == data['sources']['controller_main'], 'shared patch must match controller main')
    archive_name = REGIONAL_PATCH if regional else 'library-19.0-hotfix'
    require(Path(data['shared_patch']['path']).name == archive_name + '.tar.gz', 'unexpected shared patch name')
    patch = asset_path(path.parent, data['shared_patch'])
    with tarfile.open(patch) as archive:
        pins = json.load(archive.extractfile(REGIONAL_PIN_PATH if regional else PIN_PATH))
    if regional:
        require(set(pins) == set(exact) and
                all(all(rule.get(key) == value for key, value in exact[name].items())
                    for name, rule in pins.items()), '19.0.5 shared patch package differs from exact release receipt')
    else:
        require(set(pins) == PACKAGES | FLOORS, 'incomplete shared patch pins')
        if release == '19.0.4':
            require(all(pin['minimum'] is False for pin in pins.values()), '19.0.4 requires a resolved package set')
        for name in PACKAGES:
            require(all(data['packages'][name][key] == pins[name][key] for key in ('version', 'sha256')),
                    'shared patch package differs: ' + name)
        require(all(data['minimum_packages'][name] == pins[name]['version'] for name in FLOORS), 'shared patch floor differs')
    for item in assets(data):
        require(item['source_main'] in commits, 'asset is outside frozen source revisions')
        asset_path(path.parent, item)
    if 'private_apt' in data:
        require(regional, 'private APT staging requires the regional hotfix')
        private_apt_archive(path.parent, data['private_apt'])
    return data


def freeze(source, destination):
    """Retain exact inputs; relative paths keep the bundle usable on workers."""
    source, destination = Path(source).resolve(), Path(destination)
    data = load(source)
    destination.mkdir()
    for item in assets(data):
        target = destination / item['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(asset_path(source.parent, item), target)
    if 'private_apt' in data:
        archive = private_apt_archive(source.parent, data['private_apt'])
        shutil.copyfile(archive, destination / archive.name)
    target = destination / 'hotfix.json'
    target.write_bytes(source.read_bytes())
    return target


def run(argv, **kwargs):
    return subprocess.run([str(x) for x in argv], check=True, text=True, capture_output=True, **kwargs).stdout.strip()


def package_version(root, name, optional=False):
    try:
        return run(['chroot', root, 'dpkg-query', '-W', '-f=${Version}', name])
    except subprocess.CalledProcessError as error:
        if optional and error.returncode == 1:
            return None
        raise


def factory(root):
    require('RUN_FIRSTBOOT=true' in (root / 'etc/default/inithooks').read_text().splitlines(), 'root has already completed setup')
    for name in ['var/lib/turnkey-mail/state.json', 'var/lib/turnkey-mail/registration.json',
                 'var/lib/turnkey-hub/state.json', 'var/lib/turnkey-hub/registration.json',
                 'var/lib/hubdns/sub_apikey', 'var/lib/tklbam/key', 'var/lib/turnkey-onboarding/state.json']:
        require(not (root / name).exists(), 'initialized service state in source: ' + name)


def fix_stock_admins_permissions(root):
    """Repair only the identified stock sudo rule from older released roots."""
    directory = root / 'etc/sudoers.d'
    rule = directory / 'admins'
    if directory.is_symlink():
        return
    try:
        info = rule.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 0, 0o644)
            and sha(rule) == 'ad34c1d3d0307bec752fd7777741e3c17509f909114e3db50028d892c4e2bad1'):
        rule.chmod(0o440)
        print('Corrected permissions on the stock sudo admins rule', flush=True)


def install(root, manifest, app):
    root, manifest = Path(root), Path(manifest).resolve()
    data = load(manifest)
    row = data['apps'][app]
    factory(root)
    if data['release'] == REGIONAL_RELEASE:
        require((root / 'etc/turnkey_version').read_text().strip() == row['source_identity'],
                'mounted root differs from the frozen source identity')
    fix_stock_admins_permissions(root)
    output = run(['tklpatch-apply', root, asset_path(manifest.parent, data['shared_patch'])])
    if data['release'] == REGIONAL_RELEASE:
        require(re.search(r'(?m)^SECURITY_UPDATES_VERIFIED installed=\d+ pending=0$', output) and
                re.search(r'(?m)^KERNEL_CLEANUP_VERIFIED retained=(?!none\b)\S+ removed=.+$', output) and
                re.search(r'(?m)^SSH_MAX_AUTH_TRIES_VERIFIED value=6$', output),
                '19.0.5 patch verification markers incomplete')
        print(output, flush=True)
    package = asset_path(manifest.parent, row['identity_package'])
    identity = 'turnkey-' + app + '-' + data['technical_release']
    require(run(['dpkg-deb', '-f', package, 'Package']) == identity, 'identity DEB package name differs')
    require(run(['dpkg-deb', '-f', package, 'Version']) == '1', 'identity DEB revision differs')
    with tempfile.TemporaryDirectory(prefix='ec2-hotfix-', dir=root / 'run') as temporary:
        destination = Path(temporary) / package.name
        shutil.copyfile(package, destination)
        current = run(['chroot', root, 'dpkg-query', '-W', '-f=${Package}\n']).splitlines()
        old = [name for name in current if re.fullmatch('turnkey-' + re.escape(app) + r'-[0-9][0-9.\-]*', name) and name != identity]
        if old:
            run(['chroot', root, 'dpkg', '--purge'] + old)
        run(['chroot', root, 'dpkg', '--install', '/' + str(destination.relative_to(root))])
    if row.get('overlay'):
        with tempfile.TemporaryDirectory(prefix='ec2-overlay-') as temporary:
            for item in row['overlay']:
                target = root / item['target'].lstrip('/')
                require(target.resolve().is_relative_to(root.resolve()), 'overlay escapes candidate root')
                previous = sha(target) if target.is_file() else None
                require(previous in item['previous_sha256'] and
                        (previous is not None or not os.path.lexists(target)),
                        'overlay would overwrite an unexpected source file')
                staged = Path(temporary) / item['target'].lstrip('/')
                staged.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(asset_path(manifest.parent, item), staged)
                staged.chmod(item.get('mode', 0o644))
            run(['tklpatch-apply-overlay', root, temporary])
            for item in row['overlay']:
                os.chmod(root / item['target'].lstrip('/'), item.get('mode', 0o644))
    technical = identity + '-trixie-amd64'
    (root / 'etc/turnkey_version').write_text(technical + '\n')
    run(['bash', asset_path(manifest.parent, data['aptconf_tag']), root, 'ec2'])
    factory(root)
    marker = root / 'var/lib/turnkey-info/hotfix.json'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({'manifest_sha256': sha(manifest), 'identity': technical,
                                 'sources': data['sources'], 'app_main': row['source_main']}, sort_keys=True) + '\n')


def profile(root, manifest, app, output):
    """Index the final mounted filesystem, never the source or a booted guest."""
    root, manifest, output = Path(root), Path(manifest).resolve(), Path(output)
    data = load(manifest)
    factory(root)
    require(not any((root / name).exists() or (root / name).is_symlink() for name in
        ('tmp/tklpatch', 'etc/resolv.conf.bak', '.refresh-policy', '.refresh-policy-present',
         '.refresh-resolver', '.refresh-resolver-present', 'run/tkl-release-apt',
         'etc/apt/sources.list.d/turnkey-release-candidate.list')), 'patch cleanup is incomplete before profile')
    identity = 'turnkey-' + app + '-' + data['technical_release'] + '-trixie-amd64'
    require((root / 'etc/turnkey_version').read_text().strip() == identity, 'wrong profile identity')
    output.mkdir(parents=True, exist_ok=True)
    expected = output / (identity + '.tar.gz')
    require(not expected.exists(), 'profile output already exists; use a new candidate directory')
    with tempfile.TemporaryDirectory(prefix='ec2-profile-', dir=root / 'run') as temporary:
        temporary = Path(temporary)
        work, pristine, destination = [temporary / name for name in ['work', 'pristine', 'output']]
        for path in [work, pristine, destination]:
            path.mkdir()
        config = work / 'profile-conf'
        config.mkdir()
        for name, item in data['apps'][app]['profile_conf'].items():
            target = config / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(asset_path(manifest.parent, item), target)
            target.chmod(item.get('mode', 0o644))
        shutil.copyfile(asset_path(manifest.parent, data['profile_generator']), work / 'generate-profile')
        mounted = []
        try:
            run(['mount', '--bind', root, pristine]); mounted.append(pristine)
            run(['mount', '-o', 'remount,bind,ro', pristine])
            run(['mount', '--bind', output, destination]); mounted.append(destination)
            relative = '/' + str(temporary.relative_to(root))
            run(['chroot', root, '/usr/bin/env', '-i', 'HOME=/root', 'PATH=/usr/bin:/bin',
                 'PYTHONDONTWRITEBYTECODE=1', 'TKLBAM_LIB_PATH=/usr/lib/tklbam',
                 'PYTHONPATH=/usr/lib/tklbam:/usr/lib/tklbam/deps/lib', '/usr/lib/tklbam-pypy2/bin/pypy',
                 relative + '/work/generate-profile', '--profiles-conf=' + relative + '/work/profile-conf',
                 relative + '/pristine', relative + '/output'])
        finally:
            for path in reversed(mounted):
                run(['umount', path])
    require(expected.is_file(), 'profile generator did not produce the exact EC2 identity')
    packages = run(['chroot', root, 'dpkg-query', '-W', '-f=${Package}\t${Version}\t${Status}\n'])
    (output / 'packages.tsv').write_text(packages + '\n')
    receipt = {'profile': expected.name, 'profile_sha256': sha(expected), 'identity': identity,
               'manifest_sha256': sha(manifest), 'source_ami': data['apps'][app]['source_ami'],
               'source_main': data['apps'][app]['source_main'], 'sources': data['sources'],
               'packages_sha256': sha(output / 'packages.tsv'),
               'root_marker_sha256': sha(root / 'var/lib/turnkey-info/hotfix.json'), 'pristine': True}
    if data['release'] == REGIONAL_RELEASE:
        receipt.update(region=data['region'], source_snapshot=data['apps'][app]['source_snapshot'],
                       installed_hotfix_packages=installed_1905_packages(data['packages'], packages))
    (output / 'profile-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'profile', 'stage-apt'])
    parser.add_argument('root')
    parser.add_argument('manifest')
    parser.add_argument('app')
    parser.add_argument('--output')
    args = parser.parse_args()
    if args.action == 'install':
        install(args.root, args.manifest, args.app)
    elif args.action == 'profile':
        require(args.output, 'profile requires --output')
        profile(args.root, args.manifest, args.app, args.output)
    else:
        require(args.output, 'stage-apt requires --output')
        stage_private_apt(args.root, args.manifest, args.output)
