#!/usr/bin/env python3
"""Run the bounded real Linux Eden host settings matrix; no game-pool mutation.

Each setting is a real separate native process. The report never equates
loader success, a nonuniform image, NPad publication, gameplay or PS5 proof.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import signal
import shutil
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
GAMES={'ns1-enigma','ns2-izdoom','ns1-buttonbreak','ns2-buttonbreak'}
MAGIC={'.nso':b'NSO0','.nsp':b'PFS0','.nx':b'NXAR','.nup':b'NUP\x01'}


def sha256(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def validate_plan(root=ROOT):
    data=json.loads((root/'format_matrix/scenarios.json').read_text())
    scenarios=data.get('scenarios',[])
    cap=data.get('budget',{})
    if (data.get('schema')!=1 or cap.get('max_parallel')!=1 or
            cap.get('max_vulkan_parallel')!=1 or cap.get('max_shards')!=3 or
            not 1<=len(scenarios)<=cap.get('max_scenarios',0)<=12):
        raise ValueError('Scenario budget violated')
    if len({s['id'] for s in scenarios})!=len(scenarios):
        raise ValueError('Duplicate scenario')
    shards=data.get('shards')
    if (not isinstance(shards,list) or len(shards)!=cap['max_shards'] or
            any(not isinstance(group,list) or not group for group in shards) or
            [name for group in shards for name in group] != list(dict.fromkeys(
                name for group in shards for name in group)) or
            {name for group in shards for name in group}!={s['id'] for s in scenarios}):
        raise ValueError('Shard coverage must include every scenario exactly once')
    by_shard={name:i for i,group in enumerate(shards) for name in group}
    for trio in [('buttonbreak-ns1-nsp-pad','buttonbreak-nsp-null-renderer',
                  'buttonbreak-two-users'),
                 ('izdoom-nsp-level-move-only','izdoom-nsp-level-move-fire')]:
        if len({by_shard[name] for name in trio})!=1:
            raise ValueError('Matched renderer and host-player controls split across runners')
    for s in scenarios:
        if not re.fullmatch(r'[a-z0-9-]+',s['id']) or s['game'] not in GAMES:
            raise ValueError('Unreviewed scenario or guest')
        if s['backend'] not in ('vulkan','null') or s['players'] not in (1,2):
            raise ValueError('Unsupported backend or pad count')
        if s['players']==2 and s['game'].startswith('ns2-'):
            raise ValueError('NS2 two pad host route not qualified')
        null_ms=s.get('null_observe_ms')
        if s['backend']=='null':
            if type(null_ms) is not int or not 2000<=null_ms<=30000 or null_ms>=s['timeout']*1000-1500:
                raise ValueError('Null renderer needs bounded runtime observation with teardown margin')
        elif null_ms is not None:
            raise ValueError('Null-only observation applied to Vulkan')
        if s['pad'] not in ('neutral','confirm','confirm-four','confirm-four-move','confirm-four-move-fire') or s['xvfb']!='1280x720':
            raise ValueError('Unsupported input/surface scenario')
        if not 10<=s['timeout']<=cap['max_seconds_each']<=40:
            raise ValueError('Scenario timeout exceeds budget')
        if s.get('suite') not in ('legacy-param','new-format','route-next','ns2-format-return','nsp-romfs-causal','post-menu'):
            raise ValueError('Unreviewed scenario suite')
        if s['file'] not in ('main.nso','main.lz4.nso','main.zbic.nso',
                             'main.nsp','main.lz4.nsp','main.zbic.nsp',
                             'main.nx','main.zstd.nx','main.nup','exefs/main'):
            raise ValueError('Unsupported converted non-NRO input')
    # Matched guest settings must change only the requested single dimension.
    by_id={s['id']:s for s in scenarios}
    for control_id,trial_id,variable in (
            ('buttonbreak-ns1-nsp-pad','buttonbreak-two-users','players'),
            ('buttonbreak-ns1-nsp-pad','buttonbreak-nsp-null-renderer','backend'),
            ('izdoom-nsp-level-move-only','izdoom-nsp-level-move-fire','pad')):
        if control_id not in by_id or trial_id not in by_id:
            raise ValueError('Missing paired real-setting control')
        control,trial=by_id[control_id],by_id[trial_id]
        for field in ('game','file','backend','players','pad','xvfb','timeout'):
            if field!=variable and control[field]!=trial[field]:
                raise ValueError('Confounded parameter pair: '+control_id+'/'+trial_id+'/'+field)
        if control[variable]==trial[variable]:
            raise ValueError('Parameter pair does not vary: '+variable)
    return data


def read_guest_pad_slots(log):
    # Host user count alone cannot prove the pad frontend opened both slots.
    matches=re.findall(r'EDEN_PAD_OPEN player=(\d+) user=(-?\d+) handle=(-?\d+)',log)
    if len(matches)>4:
        raise ValueError('Excessive guest pad-open receipts')
    return [{'player':int(player),'user':int(user),'handle':int(handle)}
            for player,user,handle in matches]


def pad_slots_verified(slots,players):
    if len(slots)!=players or sorted(p['player'] for p in slots)!=list(range(1,players+1)):
        return False
    return (len({p['user'] for p in slots})==players and
            len({p['handle'] for p in slots})==players and
            all(p['handle']>0 for p in slots))


def file_qualified(source, game, name):
    input_file=source/game/name
    receipt_file=source/game/'conversion.json'
    if not input_file.is_file() or input_file.is_symlink() or not receipt_file.is_file():
        raise ValueError('Missing structural input/receipt: '+game+'/'+name)
    receipt=json.loads(receipt_file.read_text())
    match=receipt.get('outputs',{}).get(name,{})
    if (receipt.get('id')!=game or receipt.get('status')!='STRUCTURAL_CONVERSION_ONLY'
            or match.get('sha256')!=sha256(input_file)
            or match.get('bytes')!=input_file.stat().st_size):
        raise ValueError('Converted input provenance mismatch')
    suffix=input_file.suffix
    with input_file.open('rb') as stream:
        first=stream.read(4)
        if suffix=='.nx':
            stream.seek(4096)
            second=stream.read(4)
            if second!=b'NXAR':
                raise ValueError('NXAR redundant header absent')
    expected=b'NSO0' if name=='exefs/main' else MAGIC.get(suffix)
    if first!=expected:
        raise ValueError('Converted input is not the promised actual format')
    if name=='exefs/main' and not (source/game/'exefs/main.npdm').is_file():
        raise ValueError('ExeFS main has no signed-off research NPDM')
    return input_file.resolve(), receipt


def limited_read(path,limit=131072):
    if not path.is_file():
        return ''
    with path.open('rb') as f:
        return f.read(limit).decode('utf-8','replace')


def frame_digest(work):
    frame=work/'host-frame.ppm'
    if not frame.is_file() or frame.is_symlink() or not 50<=frame.stat().st_size<=3_000_000:
        return {'present':False,'nonuniform':False}
    data=frame.read_bytes()
    # Full content/scene validation is deliberately reserved for human-reviewed
    # artifacts or a separate gameplay oracle, never inferred from color alone.
    header=re.match(rb'P6\s+(\d+)\s+(\d+)\s+255\s',data)
    if header is None:
        return {'present':True,'valid_ppm':False,'nonuniform':False}
    width,height=map(int,header.groups())
    pixels=data[header.end():]
    valid=(0<width<=1920 and 0<height<=1080 and len(pixels)==3*width*height)
    a=pixels[:3]
    nonuniform=valid and any(pixels[i:i+3]!=a for i in range(0,len(pixels),3))
    return {'present':True,'valid_ppm':valid,'width':width,'height':height,
            'sha256':hashlib.sha256(data).hexdigest(),
            'nonuniform':bool(nonuniform),'scene_qualified':False}



def scan_runtime_events(paths, max_bytes=64*1024*1024):
    """Stream stdout and stderr receipts beyond the short diagnostic preview.

    No new guest logs or instruments. A late +/A/A stimulus may appear
    after 1 MiB of renderer telemetry; never treat truncated preview as
    evidence that input was not delivered.
    """
    info={'process_generation':None,'pad_steps':[], 'raw_pixels_varied':False,
          'capture_varied':False, 'present_returns':0,'lifecycle_reached':[]}
    # The first 128 KiB stdout preview is NOT a complete lifecycle oracle.
    # Read exact phase markers from the same bounded full log stream as GPU events.
    lifecycle={name.encode()+b'\tPASS':name for name in (
        'session_start','game_loaded','guest_exit_callback','core_shutdown',
        'core_destroyed','HEADLESS_COMPLETE')}
    if isinstance(paths, Path):
        paths = (paths,)
    consumed = 0
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        consumed += path.stat().st_size
        if consumed>max_bytes:
            raise ValueError('Runtime log streams exceeded bounded evidence budget')
        with path.open('rb') as stream:
            for raw in stream:
                phase=lifecycle.get(raw.rstrip(b'\r\n'))
                if phase is not None and phase not in info['lifecycle_reached']:
                    info['lifecycle_reached'].append(phase)
                if b'EDEN_HOST_PROCESS_GENERATION switch2=' in raw:
                    match=re.search(rb'EDEN_HOST_PROCESS_GENERATION switch2=(0|1)\b',raw)
                    if match is not None:
                        generation='NS2' if match.group(1)==b'1' else 'NS1'
                        if info['process_generation'] not in (None,generation):
                            raise ValueError('Contradictory process generation receipts')
                        info['process_generation']=generation
                if b'EDEN_HOST_PAD_STIMULUS stage=mock_read' in raw:
                    match=re.search(rb'EDEN_HOST_PAD_STIMULUS stage=mock_read step=(\d+) button=([a-z]+)',raw)
                    if match:
                        if len(info['pad_steps'])>=16:
                            raise ValueError('Excessive host pad input receipts')
                        info['pad_steps'].append((int(match.group(1)),match.group(2).decode('ascii')))
                if b'EDEN_HOST_FRAME stage=renderer_raw_pixels mapped=1 valid=1 varied=1' in raw:
                    info['raw_pixels_varied']=True
                if b'EDEN_HOST_FRAME stage=capture_callback varied=1' in raw:
                    info['capture_varied']=True
                if b'EDEN_HOST_FRAME stage=swapchain_present_return' in raw:
                    info['present_returns']+=1
    return info


def run_case(s,source,runtime,out):
    input_file,receipt=file_qualified(source,s['game'],s['file'])
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='encore-formats-') as td:
        work=Path(td)
        (work/'user').mkdir()
        stdout=work/'stdout.txt'
        stderr=work/'stderr.txt'
        cmd=['xvfb-run','-a','-s','-screen 0 1280x720x24',
             str(runtime),str(input_file),'--game']
        if s['backend']=='vulkan':
            cmd.append('--vulkan')
        else:
            cmd.extend(('--null-observe-ms',str(s['null_observe_ms'])))
        env=os.environ.copy()
        env.pop('EDEN_HOST_PAD_STIMULUS',None)
        env.pop('EDEN_HOST_MOCK_SIGNED_IN_USERS',None)
        env.pop('EDEN_HOST_CAPTURE_AFTER_PAD_STIMULUS',None)
        if s['players']==2:
            env['EDEN_HOST_MOCK_SIGNED_IN_USERS']='2'
        if s['pad'] in ('confirm','confirm-four','confirm-four-move','confirm-four-move-fire'):
            env['EDEN_HOST_PAD_STIMULUS']=s['pad']
            env['EDEN_HOST_CAPTURE_AFTER_PAD_STIMULUS']='confirm'
        elapsed=None
        with stdout.open('wb') as o,stderr.open('wb') as e:
            # Kill the complete xvfb-run -> shell -> guest process group after
            # a bounded timeout. Killing only the wrapper leaves live guests.
            process=subprocess.Popen(cmd,cwd=work,env=env,stdout=o,stderr=e,
                                     start_new_session=True)
            try:
                code=process.wait(timeout=s['timeout'])
                timed_out=False
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL)
                process.wait(timeout=10)
                code=None
                timed_out=True
        elapsed=round(time.monotonic()-started,3)
        output=limited_read(stdout)
        errors=limited_read(stderr)
        guest=limited_read(work/'user/log/eden_log.txt')
        pad_slots=read_guest_pad_slots(guest)
        verified_slots=pad_slots_verified(pad_slots,s['players'])
        image=frame_digest(work) if s['backend']=='vulkan' else {'present':False}
        host_events=scan_runtime_events((stdout,stderr))
        native_edges=[str(step) for step,_ in host_events['pad_steps']]
        reached=host_events['lifecycle_reached']
        status=('TIMEOUT' if timed_out else
                'RUNTIME_EXIT_'+str(code) if code not in (0,None) else
                'RUNTIME_EXIT_0')
        observed_gen=host_events['process_generation']
        if s['players']==2 and not verified_slots:
            status='HOST_PAD_CONTRACT_FAIL'
        if s['backend']=='null' and (
                code!=0 or timed_out or
                'core_shutdown' not in reached or 'core_destroyed' not in reached):
            status='HOST_NULL_OBSERVATION_FAIL'
        # Preserve bounded raw diagnostics for classification of the FIRST
        # failing milestone. No second diagnostic replay or unbounded logs.
        case_dir=out/s['id']
        case_dir.mkdir(parents=True,exist_ok=False)
        for file,name in ((stdout,'stdout.log'),(stderr,'stderr.log'),
                          (work/'user/log/eden_log.txt','guest.log')):
            if file.is_file() and not file.is_symlink():
                with file.open('rb') as src, (case_dir/name).open('wb') as dst:
                    shutil.copyfileobj(src,dst,length=1 << 20) if file.stat().st_size <= 1 << 20 else dst.write(src.read(1 << 20))
        frame=work/'host-frame.ppm'
        if frame.is_file() and not frame.is_symlink() and 0 < frame.stat().st_size <= 3_000_000:
            shutil.copyfile(frame,case_dir/'host-frame.ppm')
        return {'id':s['id'],'game':s['game'],'generation':receipt['generation'],
                'observed_process_generation':observed_gen,
                'format':s['file'],'backend':s['backend'],'players':s['players'],
                'pad':s['pad'],'duration_s':elapsed,'exit_code':code,
                'null_observe_ms':s.get('null_observe_ms'),
                'status':status,'image':image,'lifecycle_reached':reached,
                'host_mock_pad_steps':list(native_edges),
                'host_pad_slots':pad_slots,
                'host_pad_slots_verified':verified_slots,
                'host_pad_stimulus_delivered':s['pad']!='neutral' and host_events['pad_steps']==(
                    [(1,'plus'),(2,'a'),(3,'a'),(4,'a'),(5,'up'),(6,'zr')]
                    if s['pad']=='confirm-four-move-fire' else
                    [(1,'plus'),(2,'a'),(3,'a'),(4,'a'),(5,'up')]
                    if s['pad']=='confirm-four-move' else
                    [(1,'plus'),(2,'a'),(3,'a'),(4,'a')]
                    if s['pad']=='confirm-four' else
                    [] if s['pad']=='neutral' else
                    [(1,'plus'),(2,'a'),(3,'a')]),
                'process_generation_verified':observed_gen==receipt['generation'],
                'host_vulkan_presented_nonuniform_frame':bool(
                    s['backend']=='vulkan' and image.get('valid_ppm') and
                    image.get('nonuniform') and host_events['raw_pixels_varied'] and
                    host_events['capture_varied'] and host_events['present_returns']>0),
                'guest_consumed_input':False,'sustained_gameplay':False,
                'PS5_validated':False,'stderr_tail':errors[-1300:],
                'guest_log_tail':guest[-1300:]}


def execute_scenarios(scenarios, source, runtime, out, max_parallel, max_vulkan_parallel, run_one=run_case):
    """Bounded parallel independent processes; preserve plan order in evidence.

    Each invocation retains its own cwd/user directory, mock pad environment,
    Xvfb server, timeout and artifacts. Never overlap more than two Vulkan
    guests on the shared Linux/Lavapipe runner.
    """
    if not 1<=max_vulkan_parallel<=max_parallel<=3:
        raise ValueError('Unsafe concurrent GPU observation budget')
    vulkan_slots=threading.BoundedSemaphore(max_vulkan_parallel)

    def one(s):
        try:
            if s['backend']=='vulkan':
                with vulkan_slots:
                    return run_one(s,source,runtime,out)
            return run_one(s,source,runtime,out)
        except (OSError,ValueError,subprocess.SubprocessError) as error:
            return {'id':s['id'],'game':s['game'],
                    'status':'INFRA_OR_INPUT_FAILURE','reason':str(error)[:350]}

    # Bring quick, CPU-only Null observations forward so they overlap
    # a real Vulkan guest rather than waiting behind GPU reservations.
    scheduling=sorted(scenarios,key=lambda s: s['backend']!='null')
    received={}
    with ThreadPoolExecutor(max_workers=max_parallel) as workers:
        futures={workers.submit(one,s):s['id'] for s in scheduling}
        for future in as_completed(futures):
            result=future.result()
            received[result['id']]=result
            print(json.dumps({'id':result['id'],'status':result['status'],
                              'image':result.get('image',{}).get('nonuniform',False)}),flush=True)
    return [received[s['id']] for s in scenarios]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--source',type=Path)
    parser.add_argument('--runtime',type=Path)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--plan',action='store_true')
    parser.add_argument('--shard-index',type=int,choices=(0,1,2),default=None)
    parser.add_argument('--only-generation',choices=('all','NS1','NS2'),default='all')
    parser.add_argument('--only-suite',choices=('all','new-format','legacy-param','route-next','ns2-format-return','nsp-romfs-causal','post-menu'),default='all')
    args=parser.parse_args()
    plan=validate_plan(args.root)
    scenarios=[s for s in plan['scenarios']
               if args.only_generation=='all' or
               s['game'].startswith(args.only_generation.lower()+'-')]
    scenarios=[s for s in scenarios if args.only_suite=='all' or s['suite']==args.only_suite]
    if not scenarios:
        parser.error('No scenarios for requested generation')
    if args.shard_index is not None:
        selected=set(plan['shards'][args.shard_index])
        scenarios=[s for s in scenarios if s['id'] in selected]
    if args.plan:
        print(json.dumps({'status':'PLAN_VALID','scenarios':len(scenarios),
                          'max_shards':plan['budget']['max_shards'],
                          'shard_index':args.shard_index,
                          'unavailable_host_settings':plan['not_probed_host_only']},indent=2))
        return 0
    if not args.runtime or not args.source or not args.out:
        parser.error('real benchmarking needs --runtime --source --out')
    # Scoped workflow dispatches may have no case on a particular runner.
    # Still record a truthful empty shard, never a fake game PASS.
    runtime=args.runtime.resolve()
    if not runtime.is_file() or not os.access(runtime,os.X_OK):
        parser.error('canonical headless runtime missing or not executable')
    args.out.mkdir(parents=True,exist_ok=False)
    results=execute_scenarios(scenarios,args.source.resolve(),runtime,args.out,
                              plan['budget']['max_parallel'],
                              plan['budget']['max_vulkan_parallel'])
    (args.out/'results.json').write_text(json.dumps({
        'schema':1,'runtime_sha256':sha256(runtime),
        'shard_index':args.shard_index,
        'shard_status':'EXECUTED' if scenarios else 'NOT_APPLICABLE',
        'contract':'one guest run per config; no gameplay or PS5 claim',
        'cases':results,'unavailable_host_settings':plan['not_probed_host_only']
    },indent=2)+'\n')
    # The runner completed every defined case. Failures are retained as
    # actual diagnostic measurements, never transformed into gameplay PASS.
    return 0 if all(x['status'] not in
                    ('INFRA_OR_INPUT_FAILURE','HOST_PAD_CONTRACT_FAIL',
                     'HOST_NULL_OBSERVATION_FAIL') for x in results) else 1


if __name__=='__main__':
    raise SystemExit(main())
