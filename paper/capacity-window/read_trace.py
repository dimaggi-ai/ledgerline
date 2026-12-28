"""Fetch only the three needed columns of the stored ZIP. Never extract archive paths."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import http.client
import threading
import time
from urllib.parse import urlsplit
import sys
import zipfile

import duckdb

URL = "https://tre-clusterdata.oss-cn-hangzhou.aliyuncs.com/cluster-trace-v2026-maas/data/instance_daily.zip"
SIZE = 10528173427
ETAG = '"26E1E158673079FCE7E6450B315C25DD-387"'
CACHE = Path(sys.argv[1]) if __name__ == '__main__' else None


local = threading.local()


def fetch(start, end):
    """Half-open byte range. Cache only complete responses."""
    path = CACHE / f'{start}-{end}'
    if not path.exists():
        for attempt in range(4):
            try:
                url = urlsplit(URL)
                if not hasattr(local, 'conn'):
                    local.conn = http.client.HTTPSConnection(url.hostname, timeout=60)
                local.conn.request('GET', url.path, headers={
                    'If-Match': ETAG, 'Range': f'bytes={start}-{end-1}'})
                response = local.conn.getresponse()
                if (response.status != 206 or response.getheader('ETag') != ETAG
                        or response.getheader('Content-Range') != f'bytes {start}-{end-1}/{SIZE}'):
                    raise OSError(f'unexpected response {response.status}')
                data = response.read()
                break
            except (OSError, http.client.HTTPException):
                if hasattr(local, 'conn'):
                    local.conn.close()
                    del local.conn
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        if len(data) != end - start:
            raise ValueError('Unexpected range size')
        path.write_bytes(data)
    data = path.read_bytes()
    if len(data) != end - start:
        raise ValueError('Truncated cache')
    return data


def directory():
    index = CACHE / 'index.zip'
    with index.open('wb') as f:
        f.seek(SIZE - 65536)
        f.write(fetch(f.tell(), SIZE))
    with zipfile.ZipFile(index) as z:
        parts = z.infolist()
    if len(parts) != 61 or any(i.compress_type != zipfile.ZIP_STORED for i in parts):
        raise ValueError('Unexpected archive')
    return parts


def footer(info):
    # Unique simple ASCII names, no padding in this release.
    start = info.header_offset + 30 + len(info.filename.encode())
    end = start + info.file_size
    data = fetch(end - 65536, end)
    if data[-4:] != b'PAR1':
        raise ValueError('Unexpected member boundary')
    needed = int.from_bytes(data[-8:-4], 'little') + 8
    if needed > len(data):
        data = fetch(end - needed, end)
    path = CACHE / f'{start}.parquet'
    with path.open('wb') as f:
        f.write(b'PAR1')
        f.seek(info.file_size - len(data))
        f.write(data)
    return start, path, data


def main():
    CACHE.mkdir(exist_ok=True)
    db = duckdb.connect(config={'threads': 1})
    jobs = []
    hashes = {}
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        for start, path, data in pool.map(footer, directory()):
            hashes[start] = hashlib.sha256(data)
            groups = db.execute("""
                SELECT row_group_id,
                       count(*) FILTER (WHERE path_in_schema = 'day'),
                       count(*) FILTER (WHERE path_in_schema = 'gpu_hours'),
                       count(*) FILTER (WHERE path_in_schema = 'gpu_count')
                FROM parquet_metadata(?) GROUP BY row_group_id
            """, [str(path)]).fetchall()
            if not groups or any((days, hours, counts) != (1, 1, 1) for _, days, hours, counts in groups):
                raise ValueError("Missing or duplicate column")
            rows = db.execute("""
                SELECT coalesce(dictionary_page_offset, data_page_offset), total_compressed_size
                FROM parquet_metadata(?) WHERE path_in_schema IN ('day','gpu_hours','gpu_count')
                ORDER BY 1
            """, [str(path)]).fetchall()
            for offset, size in rows:
                jobs.append((start, path, offset, pool.submit(fetch, start+offset, start+offset+size)))
        for start, path, offset, task in jobs:
            chunk = task.result()
            hashes[start].update(chunk)
            with path.open('r+b') as f:
                f.seek(offset)
                f.write(chunk)
    rows = db.execute("""
        SELECT day, count(*), fsum(gpu_hours),
               count(*) FILTER (WHERE gpu_hours IS NULL OR NOT isfinite(gpu_hours) OR gpu_hours < 0
                    OR gpu_count IS NULL OR NOT isfinite(gpu_count) OR gpu_count < 0
                    OR gpu_hours > 24 * gpu_count)
        FROM read_parquet(?) GROUP BY day ORDER BY day
    """, [list(dict.fromkeys(str(job[1]) for job in jobs))]).fetchall()
    if (len(hashes) != 61 or {r[0] for r in rows} != set(range(182)) - {172}
            or sum(r[1] for r in rows) != 145083117):
        raise ValueError("Unexpected coverage or hours")
    print(json.dumps({'classes': {'etag': 'EXTERNAL', 'rows': 'EXTERNAL', 'footer_and_columns_sha256': 'DERIVED', 'daily': 'DERIVED', 'daily_rows': 'DERIVED', 'violations': 'DERIVED'}, 'etag': ETAG, 'rows': sum(r[1] for r in rows),
                      'footer_and_columns_sha256': {str(k): v.hexdigest() for k,v in hashes.items()},
                      'daily_rows': {str(d): n for d,n,_,_ in rows},
                      'violations': {str(d): k for d,_,_,k in rows if k},
                      'daily': {str(d): round(total, 6) for d, _, total, _ in rows}}, indent=2))


if __name__ == '__main__':
    main()
