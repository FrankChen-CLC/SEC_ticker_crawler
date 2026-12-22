"""Generate a reviewable macOS launchd definition without installing it."""
import argparse
import plistlib
import sys
from pathlib import Path


def generate(root,config,state_db,output,python=None):
    root=Path(root).resolve()
    def owned(value):
        value=Path(value);value=value if value.is_absolute() else root/value
        if value.is_symlink():raise ValueError('Service paths cannot be symlinks')
        value=value.resolve();value.relative_to(root);return value
    config=owned(config);state_db=owned(state_db);output=owned(output)
    if not config.is_file():raise ValueError('Create and validate refresh configuration first')
    if output.exists():raise ValueError('Preserving existing service definition')
    executable=Path(python or sys.executable).resolve()
    if not executable.is_file():raise ValueError('Python executable missing')
    logs=owned('runtime');logs.mkdir(parents=True,exist_ok=True)
    definition={'Label':'com.resora.sec-research-local','ProgramArguments':[str(executable),'-m','sec_research','refresh-loop',
        '--config',str(config),'--state-db',str(state_db),'--poll-seconds','5','--max-branches','1'],
        'WorkingDirectory':str(root),'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':60,
        'ProcessType':'Background','EnvironmentVariables':{'PYTHONUNBUFFERED':'1'},
        'StandardOutPath':str(logs/'refresh-service.stdout.log'),'StandardErrorPath':str(logs/'refresh-service.stderr.log')}
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('xb') as f:plistlib.dump(definition,f)
    output.chmod(0o600)
    return {'definition':str(output),'installed':False,'started':False,'configuration':str(config)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',default='runtime/refresh.json');parser.add_argument('--state-db',default='runtime/refresh.sqlite')
    parser.add_argument('--out',default='runtime/refresh.launchagent.plist');args=parser.parse_args()
    import json
    print(json.dumps(generate(Path(__file__).resolve().parents[1],args.config,args.state_db,args.out),indent=2))


if __name__=='__main__':main()
