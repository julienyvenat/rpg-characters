#!/usr/bin/env python3
"""Verify a built image with an isolated local Compose project; always clean it."""
import argparse
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', default='rpg-characters:task10-local')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    project = 'characters-task10-'+uuid4().hex[:16]
    env = {key: value for key, value in os.environ.items() if not key.startswith('CHARACTERS_')}
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env.update(CHARACTERS_IMAGE=args.image, CHARACTERS_LOCAL_PORT=str(port),
               CHARACTERS_UID='10001', CHARACTERS_GID='10001', CHARACTERS_DEVELOPMENT='false')
    with tempfile.TemporaryDirectory(prefix='characters-docker-smoke-') as temporary:
        empty_env = Path(temporary)/'empty.env'
        empty_env.touch(mode=0o600)
        compose = ['docker', 'compose', '--project-name', project, '--env-file', str(empty_env),
                   '--file', str(root/'compose.yaml')]

        def command(arguments):
            return subprocess.check_output(arguments, env=env, text=True).strip()

        config = json.loads(command(compose+['config', '--format', 'json']))
        service = config['services']['characters']
        assert service['read_only'] and 'ALL' in service['cap_drop']
        assert service['ports'][0]['host_ip'] == '127.0.0.1'
        assert not config['networks']['default'].get('external', False)
        assert 'labels' not in service
        assert service['environment']['CHARACTERS_DEVELOPMENT'] == 'false'
        assert not any('TOKEN' in key or 'JWKS_FILE' in key for key in service['environment'])
        base = 'http://127.0.0.1:'+str(port)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def ready(container):
            deadline = time.monotonic()+90
            while time.monotonic() < deadline:
                inspection = json.loads(command(['docker', 'inspect', container]))[0]
                if inspection['State']['Status'] in ('exited', 'dead'):
                    raise RuntimeError('Test container exited')
                try:
                    with opener.open(base+'/healthz', timeout=2) as response:
                        if json.loads(response.read()) == {'status': 'ok', 'service': 'rpg-characters'}:
                            return
                except (urllib.error.URLError, OSError, http.client.HTTPException):
                    pass
                time.sleep(.2)
            raise RuntimeError('Health readiness timeout')

        def rpc(method, params, identifier):
            body = json.dumps({'jsonrpc': '2.0', 'id': identifier, 'method': method, 'params': params}).encode()
            request = urllib.request.Request(base+'/mcp', data=body,
                headers={'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'})
            with opener.open(request, timeout=5) as response:
                value = json.loads(response.read())
            assert 'error' not in value
            return value['result']

        try:
            subprocess.run(compose+['up', '--detach', '--no-build'], env=env, check=True)
            container = command(compose+['ps', '--quiet', 'characters'])
            assert container
            ready(container)
            inspection = json.loads(command(['docker', 'inspect', container]))[0]
            assert inspection['HostConfig']['ReadonlyRootfs']
            assert inspection['Config']['User'] == 'characters'
            assert inspection['NetworkSettings']['Ports']['8002/tcp'][0]['HostIp'] == '127.0.0.1'
            print('PASS: isolated Compose, loopback, rootfs readonly, healthz', flush=True)
            probe = '''import errno, os
from jinja2 import Environment, FileSystemLoader, select_autoescape
from rpg_characters.api.frontend import ROOT, TEXT
assert '/profile' in (ROOT/'templates'/'sheet.html').read_text()
templates=Environment(loader=FileSystemLoader(ROOT/'templates'),autoescape=select_autoescape(['html']))
for item in (ROOT/'templates').glob('*.html'): templates.get_template(item.name)
rendered=templates.get_template('error.html').render(lang='fr',t=TEXT['fr'],error='<script>unsafe</script>',hub_origin='https://hub.jdr.yvenat.eu',switch_url='/characters?lang=en',csrf_token='test')
assert '&lt;script&gt;unsafe&lt;/script&gt;' in rendered
from pathlib import Path
assert os.getuid()==10001 and os.getgid()==10001
root=Path('/var/lib/characters')
assert root.stat().st_uid==10001 and root.stat().st_mode & 0o777==0o700
for path in root.glob('*.sqlite'): assert path.stat().st_mode & 0o777==0o600
fd=os.open(root/'task10-persistence',os.O_CREAT|os.O_WRONLY,0o600)
os.write(fd,b'task10-persistent');os.close(fd)
try: Path('/home/characters/task10-readonly').write_text('must fail')
except OSError as exc: assert exc.errno==errno.EROFS
else: raise AssertionError('Writable rootfs')
Path('/tmp/task10-writable').write_text('temporary')
'''
            command(['docker', 'exec', container, 'python', '-c', probe])
            for asset in ('characters.css', 'characters.js', 'htmx.min.js'):
                with opener.open(base+'/characters-static/'+asset, timeout=5) as response:
                    assert response.status == 200 and len(response.read()) > 50
            try:
                opener.open(base+'/api/v1/characters', timeout=5)
                raise AssertionError('Anonymous private route accepted')
            except urllib.error.HTTPError as error:
                assert error.code == 401
            rpc('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                'clientInfo': {'name': 'docker-smoke', 'version': '1'}}, 1)
            tools = rpc('tools/list', {}, 2)
            assert {'rest', 'apply_damage', 'service_info'} <= {item['name'] for item in tools['tools']}
            info = rpc('tools/call', {'name': 'service_info', 'arguments': {}}, 3)
            assert info['structuredContent']['service'] == 'rpg-characters'
            denied = rpc('tools/call', {'name': 'list_characters', 'arguments': {}}, 4)
            assert denied['isError'] and denied['structuredContent']['error']['code'] == 'unauthorized'
            print('PASS: UID/GID10001, volume0700, SQLite0600, assets, REST/MCP fail closed', flush=True)
            subprocess.run(compose+['restart', 'characters'], env=env, check=True)
            ready(container)
            command(['docker', 'exec', container, 'python', '-c',
                "from pathlib import Path; assert Path('/var/lib/characters/task10-persistence').read_text()=='task10-persistent'"])
            deadline = time.monotonic()+90
            while time.monotonic() < deadline:
                status = command(['docker', 'inspect', '--format', '{{.State.Health.Status}}', container])
                if status == 'healthy':
                    break
                time.sleep(.5)
            else:
                raise RuntimeError('Docker HEALTHCHECK did not become healthy')
            print('PASS: restart preserves private volume and Docker HEALTHCHECK healthy', flush=True)
        finally:
            subprocess.run(compose+['down', '--volumes', '--remove-orphans'], env=env, check=True)
            for resource, arguments in (('containers', ['ps', '--all', '--quiet']),
                                        ('volumes', ['volume', 'ls', '--quiet']),
                                        ('networks', ['network', 'ls', '--quiet'])):
                assert not command(['docker', *arguments, '--filter', 'label=com.docker.compose.project='+project]), resource
            print('PASS: dedicated test containers, volumes and network cleaned', flush=True)


if __name__ == '__main__':
    main()
