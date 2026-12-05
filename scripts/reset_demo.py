"""Archive local demo state; next startup imports the seed records afresh."""
from pathlib import Path
import shutil
from datetime import datetime
root=Path(__file__).resolve().parent.parent
runtime=root/'runtime'
if not runtime.exists():
    print('No demo state to reset.')
else:
    print('Stop the app first. This archives all demo orders, conversations, and traces.')
    if input('Type RESET to continue: ').strip()=='RESET':
        archive=root/'tmp'/('demo-backup-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
        archive.parent.mkdir(exist_ok=True)
        shutil.move(str(runtime),str(archive))
        print('Archived to',archive,'\nRestart the app for clean seed data.')
    else:print('Nothing changed.')
