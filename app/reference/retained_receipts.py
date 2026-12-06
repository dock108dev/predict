"""Original Pinnacle receipt identity and durable local evidence helpers."""
from datetime import datetime, timezone
import json
import os

ENDPOINT = 'https://api.the-odds-api.com/v4/sports/americanfootball_nfl/odds'


def now():return datetime.now(timezone.utc).isoformat()
def save(folder,name,value):
    with (folder/name).open('x') as f:
        json.dump(value,f,indent=2);f.write('\n');f.flush();os.fsync(f.fileno())
