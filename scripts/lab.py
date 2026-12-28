#!/usr/bin/env python3
"""Run the ADE lab one stage at a time from the signed-in Bash workstation."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone

VMS = ('VM1', 'VM2', 'VM3')
SCRIPTS = Path(__file__).resolve().parent
GROUP = os.environ.get('TF_VAR_group', '')
OUT = Path(os.environ.get('LAB_RESULTS', 'results')) / GROUP


def az(*args):
    cmd = ['az', *args, '--subscription', os.environ['ARM_SUBSCRIPTION_ID'],
           '--only-show-errors', '--output', 'json']
    r = subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE)
    return json.loads(r.stdout) if r.stdout.strip() else None


def save(name, value):
    path = OUT / (name + '.json')
    if path.exists():
        raise FileExistsError(f'Preserve your previous evidence first: {path}')
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def remote(vm, script, check=False):
    params = ['--parameters', 'Mode=Check'] if check else []
    response = az('vm', 'run-command', 'invoke', '-g', GROUP, '-n', vm,
                  '--command-id', 'RunPowerShellScript', '--scripts', '@' + str(SCRIPTS / script), *params)
    messages = response['value']
    output = '\n'.join(item['message'] for item in messages)
    for line in output.splitlines():
        if line.strip().startswith('{"vm"'):
            result = json.loads(line)
            if result.get('vm') == vm and all(m['level'] == 'Info' or not m['message'].strip() for m in messages if 'StdErr' in m['code']):
                return result
    raise RuntimeError(f'{vm}: no valid result from {script}: {output[-1800:]}')


def inventory():
    vms = az('vm', 'list', '-g', GROUP, '--query',
             '[].{vm:name,region:location,zone:zones[0],sku:hardwareProfile.vmSize,'
             'image:storageProfile.imageReference.version,os:storageProfile.osDisk.name,'
             'cache:storageProfile.osDisk.caching,data:storageProfile.dataDisks[].name,'
             'dataCache:storageProfile.dataDisks[].caching,role:tags.purpose}')
    if sorted(v['vm'] for v in vms) != list(VMS):
        raise ValueError('Expected exactly three lab VMs')
    for v in vms:
        if (v['role'] != 'nx-bitlocker-benchmark' or v['os'] != 'os-' + v['vm']
                or v['data'] != ['data-' + v['vm']] or v['cache'] != 'None' or v['dataCache'] != ['None']):
            raise ValueError(f'Wrong VM or disk setup: {v}')
    if len({(v['region'],v['zone'],v['sku'],v['image']) for v in vms}) != 1:
        raise ValueError('VM geometry differs')
    disks = az('disk','list','-g',GROUP,'--query',
               '[].{name:name,size:(diskSizeGB || diskSizeGb),sku:sku.name,tier:tier,sse:encryption.type,state:diskState}')
    if (len(disks) != 6 or any(d['size'] != 128 or d['sku'] != 'Premium_LRS'
                            or d['state'] != 'Attached' for d in disks)):
        raise ValueError(f'Disk geometry differs: {disks}')
    return dict(vms=vms, disks=disks)


def prepare(vm):
    result = remote(vm, 'prepare.ps1')
    if not result.get('ready') or result['fs'] != 'NTFS':
        raise ValueError(result)
    save(vm + '-prepared', result)
    print(vm, 'prepared, restarting', flush=True)
    az('vm', 'restart', '-g', GROUP, '-n', vm)


def snapshot(name):
    result = az('snapshot', 'create', '-g', GROUP, '-n', 'pre-' + name,
                '--source', name, '--sku', 'Standard_LRS', '--tags', 'purpose=nx-ade-pre',
                '--query', '{name:name,source:creationData.sourceResourceId,state:provisioningState}')
    if result['state'] != 'Succeeded' or not result['source'].lower().endswith('/disks/' + name.lower()):
        raise RuntimeError('Snapshot incomplete: ' + name)
    save('pre-' + name, {'name':result['name'], 'source':name, 'state':result['state']})
    print('Snapshot ready:', name, flush=True)


def encrypt(vm):
    volume = {'VM2':'OS', 'VM3':'ALL'}[vm]
    print('Enabling ADE', vm, volume, flush=True)
    az('vm','encryption','enable','-g',GROUP,'-n',vm,
       '--disk-encryption-keyvault',vault, '--volume-type',volume,'--query','status')
    print(vm, 'extension returned, verify guest conversion separately', flush=True)


def check(vm):
    status = remote(vm, 'measure.ps1', check=True)
    print(json.dumps(status), flush=True)
    return status


def measure(vm):
    path = vm + '-run'
    if (OUT / (path + '.json')).exists():
        raise FileExistsError('Archive old results before rerunning')
    result = remote(vm, 'measure.ps1')
    if len(result['rows']) != 24:
        raise ValueError('Incomplete result')
    save(path, result)
    print(vm, len(result['rows']), 'jobs recorded', flush=True)


def parallel(fn, items=VMS):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(fn, items))


def delete_snapshot(name):
    item = az('snapshot','show','-g',GROUP,'-n','pre-'+name,
              '--query','{tag:tags.purpose,source:creationData.sourceResourceId}')
    if item['tag'] != 'nx-ade-pre' or not item['source'].lower().endswith('/disks/' + name.lower()):
        raise ValueError('Refusing to delete an unexpected snapshot')
    az('snapshot','delete','-g',GROUP,'-n','pre-'+name)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['inventory','prepare','snapshot','encrypt','status','check','measure','remove-snapshots'])
    stage = parser.parse_args().stage
    if not re.fullmatch(r'rg-nx-enc-[a-z0-9]{4,12}', GROUP):
        parser.error('Set TF_VAR_group to the new lab group')
    if az('group','show','-n',GROUP,'--query','tags.purpose') != 'nx-bitlocker-benchmark':
        raise ValueError('Refusing to operate outside the disposable lab')
    OUT.mkdir(parents=True, exist_ok=True)
    names = [role+'-'+vm for vm in VMS[1:] for role in ('os','data')]
    if stage == 'remove-snapshots':
        existing = az('snapshot', 'list', '-g', GROUP, '--query', '[].name')
        parallel(delete_snapshot, [n for n in names if 'pre-'+n in existing])
    else:
        info = inventory()
        if stage == 'inventory':
            print(json.dumps(info, indent=2))
        elif stage == 'prepare':
            save('inventory', info)
            parallel(prepare)
        elif stage == 'snapshot':
            parallel(snapshot, names)
        elif stage == 'encrypt':
            vaults = az('keyvault','list','-g',GROUP,'--query','[].name')
            if len(vaults) != 1 or not re.fullmatch(r'nxade[0-9a-f]{14}', vaults[0]):
                raise ValueError('Unexpected vault')
            vault = vaults[0]
            complete = az('snapshot','list','-g',GROUP,'--query',
                          "[?provisioningState=='Succeeded' && tags.purpose=='nx-ade-pre'].name")
            if sorted(complete) != sorted('pre-'+n for n in names):
                raise ValueError('Check pre-ADE snapshots')
            parallel(encrypt, VMS[1:])
        elif stage == 'status':
            states = parallel(lambda vm: remote(vm, 'status.ps1'))
            save('status-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'), states)
            print(json.dumps(states, indent=2))
        elif stage in ('check','measure'):
            states = parallel(check)
            if stage == 'measure':
                save('before', states)
                parallel(measure)
