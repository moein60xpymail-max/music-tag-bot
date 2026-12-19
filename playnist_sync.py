"""One-way, authenticated snapshot bridge from Music Tag Bot to Playnist API."""
from __future__ import annotations
import json, os, time
from pathlib import Path
from typing import Any
import httpx


def _json(path: Path, default):
    try:
        value=json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value,type(default)) else default
    except (OSError,ValueError,TypeError): return default


def build_snapshot(data_dir: Path | str, user_id: int) -> dict[str, Any]:
    root=Path(data_dir)
    dynamic=_json(root/'dynamic_af_channels.json',{})
    entries=dynamic.get(str(int(user_id)),[]) if isinstance(dynamic,dict) else []
    counts=_json(root/'full_archive_counts.json',{})
    user_counts=((counts.get('users') or {}).get(str(int(user_id))) or {}) if isinstance(counts,dict) else {}
    archives=[]
    for item in entries:
        if not isinstance(item,dict) or not item.get('chat_id') or not item.get('artist'): continue
        try: cid=int(item['chat_id'])
        except (TypeError,ValueError): continue
        rec=user_counts.get(str(cid)) or {}
        archives.append({'chat_id':cid,'artist':str(item.get('artist') or ''),
            'username':str(item.get('username') or ''),'invite_link':str(item.get('invite_link') or ''),
            'albums':int(rec.get('albums',0) or 0),'tracks':int(rec.get('tracks',0) or 0),
            'counter_registered':bool(rec)})
    archives.sort(key=lambda x:x['artist'].casefold())
    try:
        import stats_store
        stats=stats_store.StatsStore(root).snapshot()
    except Exception: stats={}
    dashboard={'bot_status':'online','archives':len(archives),
        'artists':len({x['artist'].strip().casefold() for x in archives if x['artist'].strip()}),
        'albums':sum(x['albums'] for x in archives),'archive_tracks':sum(x['tracks'] for x in archives),
        'statistics':stats}
    return {'dashboard':dashboard,'archives':archives,'generated_at':int(time.time())}


def post_snapshot(data_dir: Path | str, user_id: int) -> bool:
    base=os.getenv('PLAYNIST_API_URL','').strip().rstrip('/')
    secret=os.getenv('PLAYNIST_SYNC_SECRET','').strip()
    if not base or len(secret)<32: return False
    payload=build_snapshot(data_dir,user_id)
    try:
        with httpx.Client(timeout=15.0) as client:
            r=client.post(base+'/internal/v1/snapshot',headers={'X-Playnist-Sync-Key':secret},
                json={'user_id':int(user_id),'payload':payload})
            r.raise_for_status()
        return True
    except Exception as exc:
        print(f'PLAYNIST_SYNC_ERROR: {type(exc).__name__}: {exc}')
        return False


def publish_login_code(user_id: int, code: str, ttl_seconds: int=300) -> bool:
    base=os.getenv('PLAYNIST_API_URL','').strip().rstrip('/')
    secret=os.getenv('PLAYNIST_SYNC_SECRET','').strip()
    if not base or len(secret)<32: return False
    try:
        with httpx.Client(timeout=15.0) as client:
            r=client.post(base+'/internal/v1/login-code',headers={'X-Playnist-Sync-Key':secret},
                json={'user_id':int(user_id),'code':str(code),'ttl_seconds':int(ttl_seconds)})
            r.raise_for_status()
        return True
    except Exception as exc:
        print(f'PLAYNIST_LOGIN_SYNC_ERROR: {type(exc).__name__}: {exc}')
        return False


def start_snapshot_loop(data_dir: Path | str, user_id: int, interval: int=60) -> None:
    import threading
    if not user_id or not os.getenv('PLAYNIST_API_URL') or len(os.getenv('PLAYNIST_SYNC_SECRET',''))<32: return
    def loop():
        while True:
            post_snapshot(data_dir,user_id)
            time.sleep(max(30,int(interval)))
    threading.Thread(target=loop,name='playnist-snapshot-sync',daemon=True).start()

def publish_import_channel(user_id: int, channel: dict[str, Any]) -> bool:
    """Publish the owner's Import channel registration to Playnist API."""
    base=os.getenv('PLAYNIST_API_URL','').strip().rstrip('/')
    secret=os.getenv('PLAYNIST_SYNC_SECRET','').strip()
    if not base or len(secret)<32: return False
    try:
        with httpx.Client(timeout=15.0) as client:
            r=client.post(base+'/internal/v1/import-channel',
                headers={'X-Playnist-Sync-Key':secret},
                json={'user_id':int(user_id),'channel':channel})
            r.raise_for_status()
        return True
    except Exception as exc:
        print(f'PLAYNIST_IMPORT_CHANNEL_SYNC_ERROR: {type(exc).__name__}: {exc}')
        return False



def publish_import_event(user_id: int, chat_id: int, message_id: int, kind: str,
                         file_id: str = '', file_unique_id: str = '', title: str = '',
                         performer: str = '', file_name: str = '', caption: str = '',
                         mime_type: str = '', duration: int | None = None, thumb_file_id: str = '') -> bool:
    base=os.getenv('PLAYNIST_API_URL','').strip().rstrip('/')
    secret=os.getenv('PLAYNIST_SYNC_SECRET','').strip()
    if not base or len(secret)<32:
        print(f'PLAYNIST_IMPORT_EVENT_CONFIG_ERROR: api_url_set={bool(base)} sync_secret_length={len(secret)}')
        return False
    payload={'user_id':int(user_id),'chat_id':int(chat_id),'message_id':int(message_id),
             'kind':kind,'file_id':file_id,'file_unique_id':file_unique_id,'title':title,
             'performer':performer,'file_name':file_name,'caption':caption,'mime_type':mime_type,
             'thumb_file_id':thumb_file_id or ''}
    if duration is not None:
        try:
            payload['duration'] = int(duration)
        except (TypeError, ValueError):
            pass
    try:
        with httpx.Client(timeout=15.0) as client:
            r=client.post(base+'/internal/v1/import/event',
                headers={'X-Playnist-Sync-Key':secret},json=payload)
            if r.is_error:
                print(f'PLAYNIST_IMPORT_EVENT_HTTP_ERROR: status={r.status_code} body={r.text[:1000]}')
                r.raise_for_status()
        print(f'PLAYNIST_IMPORT_EVENT_OK: status={r.status_code} kind={kind} message_id={message_id}')
        return True
    except Exception as exc:
        print(f'PLAYNIST_IMPORT_EVENT_ERROR: {type(exc).__name__}: {exc}')
        return False
