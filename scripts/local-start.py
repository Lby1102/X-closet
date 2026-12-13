"""Local Windows delivery. Runtime credentials never enter a service command line."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess as sp
import sys
import time
import uuid
from urllib.request import ProxyHandler, build_opener

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
BACK = ROOT / 'backend'
FRONT = ROOT / 'frontend'
RUN = BACK / 'runtime' / 'local-delivery'
STATE = RUN / 'state.json'
CREDS = RUN / 'postgres.env'
DB = 'xcloset-delivery-db'
VOL = DB + '-data'
OWNER = hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()[:24]
LABEL = 'com.xcloset.delivery.owner'
HIDDEN = getattr(sp, 'CREATE_NO_WINDOW', 0)
HOST = '127.0.0.1'
ROLES = ('api', 'worker', 'frontend')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def parser():
    p = argparse.ArgumentParser(description='Windows local-only X Closet delivery')
    p.add_argument('action', choices=['start', 'stop', 'status'])
    g = p.add_mutually_exclusive_group()
    g.add_argument('--real', action='store_true', help='require genuine model configuration')
    g.add_argument('--demo', action='store_true', help='offline rules + mock try-on (default)')
    p.add_argument('--weather', choices=['hot', 'rain', 'off', 'live'])
    p.add_argument('--python', help='backend python.exe (or set XCLOSET_PYTHON)')
    p.add_argument('--clip', action='store_true', help='use preinstalled CLIP and pinned local cache')
    p.add_argument('--skip-docker', action='store_true', help='require existing XCLOSET_DATABASE_URL')
    p.add_argument('--db-port', type=int, default=55439)
    p.add_argument('--api-port', type=int, default=8040)
    p.add_argument('--frontend-port', type=int, default=5179)
    p.add_argument('--ready-timeout', type=float, default=60)
    p.add_argument('--frontend-mode', choices=['dev', 'preview'], default='dev')
    return p


def write_json(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


@contextlib.contextmanager
def locked():
    import msvcrt
    RUN.mkdir(parents=True, exist_ok=True)
    with (RUN / 'launcher.lock').open('a+b') as file:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('Another local delivery operation is in progress.') from None
        yield  # Closing the handle releases the lock, including on crash.


def choose_python(args):
    external = ROOT.parent / '.zcode'
    explicit = args.python or os.environ.get('XCLOSET_PYTHON')
    candidates = [Path(explicit)] if explicit else [
        external / ('clip-venv' if args.clip else 'xcloset-venv') / 'Scripts/python.exe',
        BACK / '.venv/Scripts/python.exe', Path(sys.executable)]
    for exe in candidates:
        if exe.is_file():
            rc = sp.run([str(exe.resolve()), '-I', '-c', 'import dotenv,uvicorn,alembic,psycopg2'],
                        stdout=sp.DEVNULL, stderr=sp.DEVNULL, creationflags=HIDDEN).returncode
            if not rc:
                return str(exe.resolve())
    raise RuntimeError('Use --python with an environment containing backend/requirements.txt.')


def backend_env(args):
    from dotenv import dotenv_values  # Installed via backend/requirements.txt.
    env = {}
    files = [BACK / '.env']
    if args.real:
        files.append(BACK / 'runtime/delivery-private/relay.env')
    for file in files:
        if file.is_file():
            env.update({k.upper(): v for k, v in dotenv_values(file, encoding='utf-8-sig').items()
                        if v is not None and k.upper().startswith(('XCLOSET_', 'HF_', 'VITE_DEMO_USER_ID'))})
    env.update(os.environ)
    def get(name):
        return env.get('XCLOSET_' + name, '').strip()
    def set_options(**values):
        env.update({'XCLOSET_' + k: v for k, v in values.items()})
    if args.real:
        env['XCLOSET_JOB_TIMEOUT_SECONDS'] = get('JOB_TIMEOUT_SECONDS') or '900'
        vision = ['VISION_API_KEY', 'VISION_BASE_URL', 'VISION_MODEL']
        text = ['TEXT_API_KEY', 'TEXT_BASE_URL', 'TEXT_MODEL']
        missing = [key for key in vision + text if not get(key)]
        require(not missing, '--real requires ' + ', '.join('XCLOSET_' + k for k in missing))
        set_options(RECOMMENDATION_BACKEND='model', CONTEXT_BACKEND='model', TREND_EXTRACTION_BACKEND='model',
                    VISUAL_REVIEW_ENABLED='true', ROUTE_KEYWORD_ONLY='false', WEATHER_FIXTURES='')
        provider = get('TRYON_PROVIDER') or ('relay' if get('IMAGE_EDIT_MODEL') else '')
        require(provider, 'Configure relay/image-edit or FASHN for try-on; explicitly set mock for a mixed demonstration.')
        set_options(TRYON_PROVIDER=provider)
        require(provider in {'mock', 'relay', 'fashn'}, 'Unknown XCLOSET_TRYON_PROVIDER.')
        if provider == 'relay':
            require(get('IMAGE_EDIT_MODEL'), 'Relay try-on requires XCLOSET_IMAGE_EDIT_MODEL.')
        if provider == 'fashn':
            require(get('TRYON_API_KEY'), 'FASHN requires XCLOSET_TRYON_API_KEY.')
    else:
        set_options(TEXT_API_KEY='', VISION_API_KEY='', VISION_BASE_URL='', VISION_MODEL='', TRYON_API_KEY='',
                    RECOMMENDATION_BACKEND='rule', CONTEXT_BACKEND='rule', TREND_EXTRACTION_BACKEND='rule',
                    TREND_SEARCH_BACKEND='filter', VISUAL_REVIEW_ENABLED='false', TRYON_PROVIDER='mock',
                    ROUTE_KEYWORD_ONLY='true', WEATHER_FIXTURES=args.weather or 'hot', REDIS_URL='')
    weather = args.weather or ('live' if args.real else 'hot')
    set_options(WEATHER_FIXTURES='' if weather == 'live' else weather)
    clip = args.clip or (args.real and get('EMBEDDING_PROVIDER') == 'clip')
    set_options(JOB_BACKEND='polling', SQL_ECHO='false', DEBUG='false', REVIEW_SCENARIO_STYLIST='false',
                EMBEDDING_PROVIDER='clip' if clip else 'hash',
                MEDIA_ROOT=str((BACK / (get('MEDIA_ROOT') or RUN / 'uploads')).resolve()))
    if get('TREND_SEARCH_BACKEND') == 'clip':
        require(clip, 'CLIP trend search requires --clip.')
    if clip:
        env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        probe = """from app.liuboyuan.embedding_api import CLIP_MODEL, CLIP_REVISION
from huggingface_hub import snapshot_download
from pathlib import Path
from transformers import CLIPModel, CLIPImageProcessor
p=Path(snapshot_download(CLIP_MODEL,revision=CLIP_REVISION,local_files_only=True))
assert all((p/x).is_file() for x in ('config.json','preprocessor_config.json'))
assert any((p/x).is_file() for x in ('model.safetensors','pytorch_model.bin'))
"""
        require((BACK / 'requirements-embedding.txt').is_file() and
                not sp.run([sys.executable, '-c', probe], cwd=BACK, env=env, stdout=sp.DEVNULL,
                           stderr=sp.DEVNULL, creationflags=HIDDEN).returncode,
                'CLIP dependencies or pinned cache missing. See backend/docs/local-clip.md; no download attempted.')
    env.update(PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8')
    user = env.get('VITE_DEMO_USER_ID', '').strip() or 'u_demo'
    allowed = get('PRESET_USERS') if 'XCLOSET_PRESET_USERS' in env else 'u_1,u_demo'
    require(not allowed or user in [s.strip() for s in allowed.split(',')], 'VITE_DEMO_USER_ID is not in XCLOSET_PRESET_USERS.')
    return env, user


def docker(*args, check=True, timeout=40):
    r = sp.run(['docker', *args], capture_output=True, creationflags=HIDDEN, timeout=timeout)
    require(not check or not r.returncode, 'Docker ' + args[0] + ' failed. Check Docker Desktop and the dedicated resource.')
    return r.stdout.decode('utf-8', errors='replace').strip() if not r.returncode else None


def database(args, env, state):
    if args.skip_docker:
        require(env.get('XCLOSET_DATABASE_URL', '').strip(), '--skip-docker requires XCLOSET_DATABASE_URL.')
        return
    label = f'{LABEL}={OWNER}'
    containers = docker('ps', '-a', '--format', '{{.Names}}').splitlines()
    volumes = docker('volume', 'ls', '--format', '{{.Name}}').splitlines()
    if VOL in volumes:
        require(docker('volume', 'inspect', '-f', '{{index .Labels "'+LABEL+'"}}', VOL) == OWNER,
                'Refusing to use a volume owned by another project.')
    if DB in containers:
        require(docker('inspect', '-f', '{{index .Config.Labels "'+LABEL+'"}}', DB) == OWNER,
                'Refusing to use a container owned by another project.')
        ports = json.loads(docker('inspect', '-f', '{{json .HostConfig.PortBindings}}', DB))
        require(ports == {'5432/tcp': [{'HostIp': HOST, 'HostPort': str(args.db_port)}]},
                'Existing DB binding differs; use its original --db-port.')
    if not CREDS.exists():
        require(DB not in containers and VOL not in volumes, 'Restore the original runtime/postgres.env; existing data was not touched.')
        with CREDS.open('x', encoding='ascii') as f:
            f.write('POSTGRES_USER=xc_' + secrets.token_hex(5) + '\nPOSTGRES_DB=xcloset_delivery\nPOSTGRES_PASSWORD=' + secrets.token_urlsafe(32) + '\n')
    from dotenv import dotenv_values
    c = dotenv_values(CREDS)
    require(all(c.get('POSTGRES_'+k) for k in ('USER','DB','PASSWORD')), 'Invalid local postgres.env.')
    if VOL not in volumes:
        docker('volume', 'create', '--label', label, VOL)
    if DB not in containers:
        docker('create', '--name', DB, '--label', label, '--env-file', str(CREDS), '-p', f'{HOST}:{args.db_port}:5432',
               '-v', f'{VOL}:/var/lib/postgresql/data', 'pgvector/pgvector:pg16', timeout=300)
    cid = docker('inspect', '-f', '{{.Id}}', DB)
    started = docker('inspect', '-f', '{{.State.Running}}', cid) != 'true'
    state['db'] = {'id': cid, 'started': started}
    write_json(STATE, state)
    if started:
        docker('start', cid)
    deadline = time.monotonic() + args.ready_timeout
    while docker('exec', cid, 'pg_isready', '-U', c['POSTGRES_USER'], '-d', c['POSTGRES_DB'], check=False) is None:
        require(time.monotonic() < deadline, 'PostgreSQL readiness timed out.')
        time.sleep(.5)
    from sqlalchemy import URL
    env['XCLOSET_DATABASE_URL'] = URL.create('postgresql+psycopg2', username=c['POSTGRES_USER'], password=c['POSTGRES_PASSWORD'],
        host=HOST, port=args.db_port, database=c['POSTGRES_DB']).render_as_string(hide_password=False)


# Each supervisor joins a uniquely named Windows Job before spawning its command.
# Descendants inherit membership. Stop terminates a verified Job HANDLE, never a PID.
def kernel():
    from ctypes import wintypes as w
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    for name, result, args in [
        ('CreateJobObjectW', w.HANDLE, [w.LPVOID,w.LPCWSTR]), ('OpenJobObjectW', w.HANDLE,[w.DWORD,w.BOOL,w.LPCWSTR]),
        ('OpenProcess', w.HANDLE,[w.DWORD,w.BOOL,w.DWORD]), ('GetCurrentProcess', w.HANDLE,[]),
        ('AssignProcessToJobObject', w.BOOL,[w.HANDLE,w.HANDLE]), ('IsProcessInJob',w.BOOL,[w.HANDLE,w.HANDLE,ctypes.POINTER(w.BOOL)]),
        ('TerminateJobObject', w.BOOL,[w.HANDLE,w.UINT]), ('CloseHandle',w.BOOL,[w.HANDLE])]:
        fn = getattr(k, name); fn.argtypes = args; fn.restype = result
    return k


def job_name(r, role):
    require(uuid.UUID(r).hex == r and role in ROLES, 'Invalid run identity.')
    return f'Local\\xcloset-{OWNER}-{r}-{role}'


def supervise(run, role, cwd, *command):
    require(Path.cwd().samefile(cwd), 'Supervisor workdir mismatch.')
    k = kernel()
    job = k.CreateJobObjectW(None, job_name(run, role))
    require(job and ctypes.get_last_error() != 183, 'Cannot create unique service job.')
    require(k.AssignProcessToJobObject(job, k.GetCurrentProcess()), 'Cannot contain service process tree.')
    return sp.call(command, cwd=cwd, stdin=sp.DEVNULL, creationflags=HIDDEN)


def inspect_entry(run, entry, stop=False):
    from ctypes import wintypes as w
    role, pid = entry['role'], int(entry['pid'])
    k = kernel()
    job = k.OpenJobObjectW(4 | (8 if stop else 0), False, job_name(run, role))
    if not job:
        require(ctypes.get_last_error() == 2, 'Cannot inspect service job; state retained.')
        return 'stopped'
    try:
        process = k.OpenProcess(0x1000, False, pid)
        require(process, 'Supervisor missing or inaccessible; refusing to stop an unverified job.')
        try:
            member = w.BOOL()
            require(k.IsProcessInJob(process, job, ctypes.byref(member)) and member.value, 'PID identity mismatch; no process killed.')
            # Membership binds the live PID to this project/run/role; verify the exact launch command and cwd too.
            ps = f"[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); (Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction Stop).CommandLine"
            actual = sp.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',ps], creationflags=HIDDEN).decode('utf-8').strip()
            expected = [entry['launcher'], str(SCRIPT), '__child', run, role, entry['cwd'], *entry['command']]
            require(actual == sp.list2cmdline(expected), 'Command/workdir mismatch; no process killed.')
            if stop:
                require(k.TerminateJobObject(job, 0), 'Could not terminate verified service job.')
            return 'stopped' if stop else 'running'
        finally:
            k.CloseHandle(process)
    finally:
        k.CloseHandle(job)


def spawn(state, role, cwd, command, env):
    # Use the base interpreter for the stdlib supervisor: venv redirectors spawn a second python.exe.
    launcher = sys._base_executable
    entry = dict(role=role, launcher=launcher, cwd=str(cwd), command=command)
    with (RUN / (role+'.log')).open('wb') as log:
        p = sp.Popen([launcher, str(SCRIPT), '__child', state['run_id'], role, str(cwd), *command],
                     cwd=cwd, env=env, stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT, creationflags=HIDDEN)
    entry['pid'] = p.pid
    state['processes'].append(entry)
    write_json(STATE, state)
    deadline = time.monotonic() + 10
    while inspect_entry(state['run_id'], entry) != 'running':
        if p.poll() is not None or time.monotonic() > deadline:
            p.kill()  # Popen retains the original Windows process HANDLE.
            raise RuntimeError(role + ' supervisor failed; see its log.')
        time.sleep(.05)
    return p


def stop_state(state, rollback=False):
    for entry in reversed(state['processes']):
        inspect_entry(state['run_id'], entry, stop=True)
    db = state.get('db')
    if db and (not rollback or db['started']):
        cid = db['id']
        require(docker('inspect', '-f', '{{index .Config.Labels "'+LABEL+'"}}', cid) == OWNER, 'DB ownership mismatch.')
        docker('stop', cid)
    STATE.unlink(missing_ok=True)


def ready(url, processes, timeout, api=False):
    deadline = time.monotonic() + timeout
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        require(all(p.poll() is None for p in processes), 'A delivery process exited before readiness; see service logs.')
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    if not api:
                        return
                    body = json.load(response)
                    if body.get('status') == 'ok' and body.get('job_backend') == 'polling':
                        return body
        except (OSError, ValueError):
            pass
        time.sleep(.25)
    raise RuntimeError('Readiness timed out: ' + url)


def start(args):
    require(not STATE.exists(), 'Existing delivery state: use status, then stop before restarting.')
    ports = [args.api_port,args.frontend_port] + ([] if args.skip_docker else [args.db_port])
    require(len(set(ports)) == len(ports) and all(1024 <= n <= 65535 for n in ports), 'Invalid or overlapping ports.')
    require(math.isfinite(args.ready_timeout) and args.ready_timeout > 0, 'Invalid readiness timeout.')
    for port in ports[:2]:
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind((HOST,port))
    require(shutil.which('npm.cmd') and (FRONT / 'node_modules/vite/bin/vite.js').is_file(), 'Prepare frontend with npm ci first.')
    if args.frontend_mode == 'preview':
        require((FRONT / 'dist/index.html').is_file(), 'Preview requires an existing npm run build output.')
    env, user = backend_env(args)
    front_env = {k:v for k,v in os.environ.items() if not k.upper().startswith(('XCLOSET_','VITE_','X_CLOSET_'))}
    front_env.update(VITE_DEMO_USER_ID=user, VITE_VISION_MODE='backend' if args.real else 'mock', X_CLOSET_API_TARGET=f'http://{HOST}:{args.api_port}')
    state = {'run_id': uuid.uuid4().hex, 'mode': 'real' if args.real else 'demo', 'processes': []}
    write_json(STATE, state)
    try:
        database(args, env, state)
        with (RUN/'migration.log').open('wb') as log:
            sp.run([sys.executable,'-m','alembic','upgrade','head'], cwd=BACK, env=env, stdout=log, stderr=sp.STDOUT,
                   creationflags=HIDDEN, timeout=180, check=True)
        api = spawn(state, 'api', BACK, [sys.executable,'-m','uvicorn','app.main:app','--host',HOST,'--port',str(args.api_port)], env)
        health = ready(f'http://{HOST}:{args.api_port}/healthz', [api], args.ready_timeout, api=True)
        if args.real:
            require(health.get('assembly', {}).get('recommendation') and health.get('handlers', {}).get('recommendation') not in (None,'mock'), 'Real recommendation assembly unavailable.')
        worker = spawn(state, 'worker', BACK, [sys.executable,'-m','app.guozijun.worker','--loop'], env)
        # cmd resolves npm.cmd via the existing PATH; only fixed tokens and a validated integer enter cmd.
        front = spawn(state, 'frontend', FRONT, [str(Path(os.environ['SystemRoot'])/'System32/cmd.exe'), '/d','/c','npm.cmd','run',args.frontend_mode,'--','--host',HOST,'--port',str(args.frontend_port),'--strictPort'], front_env)
        ready(f'http://{HOST}:{args.frontend_port}/', [api,worker,front], args.ready_timeout)
        deadline = time.monotonic() + args.ready_timeout
        while 'Worker 常驻启动'.encode() not in (RUN/'worker.log').read_bytes()[:32768]:
            require(worker.poll() is None and time.monotonic() < deadline, 'Polling worker did not finish assembly; see worker.log.')
            time.sleep(.25)
        require(all(p.poll() is None for p in (api,worker,front)), 'A process exited during startup.')
    except BaseException:
        stop_state(state, rollback=True)
        raise
    print(f"{state['mode']} ready; try-on={env.get('XCLOSET_TRYON_PROVIDER') or 'mock'}; frontend=http://{HOST}:{args.frontend_port}; API=http://{HOST}:{args.api_port}/healthz")
    print('Logs:', RUN)
    return 0


def main(argv):
    if argv[:1] == ['__child']:
        return supervise(*argv[1:])
    selected = argv[:1] == ['__start']
    args = parser().parse_args(argv[1:] if selected else argv)
    require(os.name == 'nt', 'Requires Windows.')
    if args.action == 'start' and not selected:
        exe = choose_python(args)
        return sp.call([exe, str(SCRIPT), '__start', *argv])
    if args.action != 'start' and not RUN.is_dir():
        print('stopped'); return 0
    with locked():
        if args.action == 'start':
            return start(args)
        if not STATE.exists():
            print('stopped'); return 0
        state = json.loads(STATE.read_text(encoding='utf-8'))
        if args.action == 'stop':
            stop_state(state); print('stopped; data retained'); return 0
        print('mode:', state['mode'], 'run_id:', state['run_id'])
        statuses = []
        for entry in state['processes']:
            s = inspect_entry(state['run_id'], entry); statuses.append(s)
            print(entry['role'], s, 'pid:', entry['pid'])
        if state.get('db'):
            print('db running:', docker('inspect', '-f', '{{.State.Running}}', state['db']['id']))
        print('Logs:', RUN)
        return int(statuses != ['running'] * 3)


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, RuntimeError, sp.SubprocessError) as exc:
        print('Error:', str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, '| Logs:', RUN, file=sys.stderr)
        sys.exit(1)
