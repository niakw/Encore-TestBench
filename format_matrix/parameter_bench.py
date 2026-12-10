#!/usr/bin/env python3
"""Run the bounded real Linux Eden host settings matrix; no game-pool mutation.

Each setting is a real separate native process. The report never equates
loader success, a nonuniform image, NPad publication, gameplay or PS5 proof.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
GAMES={'ns1-enigma','ns2-izdoom','ns1-buttonbreak','ns2-buttonbreak'}
MAGIC={'.nso':b'NSO0','.nsp':b'PFS0','.nx':b'NXAR'}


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
    if data.get('schema')!=1 or cap.get('max_parallel')!=1 or not 1<=len(scenarios)<=8:
        raise ValueError('Scenario budget violated')
    if len({s['id'] for s in scenarios})!=len(scenarios):
        raise ValueError('Duplicate scenario')
    for s in scenarios:
        if not re.fullmatch(r'[a-z0-9-]+',s['id']) or s['game'] not in GAMES:
            raise ValueError('Unreviewed scenario or guest')
        if s['backend'] not in ('vulkan','null') or s['players'] not in (1,2):
            raise ValueError('Unsupported backend or pad count')
        if s['players']==2 and s['game'].startswith('ns2-'):
            raise ValueError('NS2 two pad host route not qualified')
        if s['pad'] not in ('neutral','confirm') or s['xvfb']!='1280x720':
            raise ValueError('Unsupported input/surface scenario')
        if not 10<=s['timeout']<=cap['max_seconds_each']<=40:
            raise ValueError('Scenario timeout exceeds budget')
        if s['file'] not in ('main.nso','main.lz4.nso',
                             'main.nsp','main.lz4.nsp',
                             'main.nx','main.zstd.nx'):
            raise ValueError('Unsupported converted non-NRO input')
    return data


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
    if first!=MAGIC.get(suffix):
        raise ValueError('Converted input is not the promised actual format')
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
        env=os.environ.copy()
        env.pop('EDEN_HOST_PAD_STIMULUS',None)
        env.pop('EDEN_HOST_MOCK_SIGNED_IN_USERS',None)
        env.pop('EDEN_HOST_CAPTURE_AFTER_PAD_STIMULUS',None)
        if s['players']==2:
            env['EDEN_HOST_MOCK_SIGNED_IN_USERS']='2'
        if s['pad']=='confirm':
            env['EDEN_HOST_PAD_STIMULUS']='confirm'
            env['EDEN_HOST_CAPTURE_AFTER_PAD_STIMULUS']='confirm'
        elapsed=None
        with stdout.open('wb') as o,stderr.open('wb') as e:
            try:
                code=subprocess.run(cmd,cwd=work,env=env,stdout=o,stderr=e,
                                    timeout=s['timeout'],check=False).returncode
                timed_out=False
            except subprocess.TimeoutExpired:
                code=None
                timed_out=True
        elapsed=round(time.monotonic()-started,3)
        output=limited_read(stdout)
        errors=limited_read(stderr)
        guest=limited_read(work/'user/log/eden_log.txt')
        image=frame_digest(work) if s['backend']=='vulkan' else {'present':False}
        native_edges=re.findall(r'EDEN_HOST_PAD_STIMULUS stage=mock_read step=(\d+)',errors)
        lifecycle=['session_start','game_loaded','guest_exit_callback',
                   'core_shutdown','core_destroyed']
        reached=[name for name in lifecycle if name+'\tPASS' in output]
        status=('TIMEOUT' if timed_out else
                'GUEST_EXIT_'+str(code) if code not in (0,None) else
                'HOST_EXIT_0')
        return {'id':s['id'],'game':s['game'],'generation':receipt['generation'],
                'format':s['file'],'backend':s['backend'],'players':s['players'],
                'pad':s['pad'],'duration_s':elapsed,'exit_code':code,
                'status':status,'image':image,'lifecycle_reached':reached,
                'host_mock_pad_steps':list(native_edges),
                'guest_consumed_input':False,'sustained_gameplay':False,
                'PS5_validated':False,'stderr_tail':errors[-1300:],
                'guest_log_tail':guest[-1300:]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--source',type=Path)
    parser.add_argument('--runtime',type=Path)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--plan',action='store_true')
    args=parser.parse_args()
    plan=validate_plan(args.root)
    if args.plan:
        print(json.dumps({'status':'PLAN_VALID','scenarios':len(plan['scenarios']),
                          'unavailable_host_settings':plan['not_probed_host_only']},indent=2))
        return 0
    if not args.runtime or not args.source or not args.out:
        parser.error('real benchmarking needs --runtime --source --out')
    runtime=args.runtime.resolve()
    if not runtime.is_file() or not os.access(runtime,os.X_OK):
        parser.error('canonical headless runtime missing or not executable')
    args.out.mkdir(parents=True,exist_ok=False)
    results=[]
    for s in plan['scenarios']:
        try:
            result=run_case(s,args.source.resolve(),runtime,args.out)
        except (OSError,ValueError,subprocess.SubprocessError) as error:
            result={'id':s['id'],'game':s['game'],'status':'INFRA_OR_INPUT_FAILURE',
                    'reason':str(error)[:350]}
        results.append(result)
        print(json.dumps({'id':result['id'],'status':result['status'],
                          'image':result.get('image',{}).get('nonuniform',False)}),flush=True)
    (args.out/'results.json').write_text(json.dumps({
        'schema':1,'runtime_sha256':sha256(runtime),
        'contract':'one guest run per config; no gameplay or PS5 claim',
        'cases':results,'unavailable_host_settings':plan['not_probed_host_only']
    },indent=2)+'\n')
    # The runner completed every defined case. Failures are retained as
    # actual diagnostic measurements, never transformed into gameplay PASS.
    return 0 if all(x['status']!='INFRA_OR_INPUT_FAILURE' for x in results) else 1


if __name__=='__main__':
    raise SystemExit(main())
