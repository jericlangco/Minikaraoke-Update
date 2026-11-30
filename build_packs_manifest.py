#!/usr/bin/env python3
"""Build and verify the Mini Karaoke MIDI packs manifest (runs in GitHub Actions).

For each pack it downloads the real ZIP from Google Drive, then computes
sha256, size and unpacked size, tests the ZIP, and counts the MIDI/KAR files.
Nothing is invented: if any step fails, no manifest is written.

The live midi-library/packs.json is only READ, never changed.

Modes:
  test-pack-001  download Pack 001 only; writes generated/packs.test.json
  all-packs      download all 48; writes generated/packs.json
"""
import argparse, hashlib, json, os, shutil, sys, tempfile, time, urllib.request, zipfile

SONG_EXT = ('.mid', '.midi', '.kar')
URL = 'https://drive.usercontent.google.com/download?id={}&export=download&confirm=t'
UA = 'Mozilla/5.0 (compatible; MiniKaraokeManifestBuilder/1.0)'


def download(url, dest, tries=4):
    """Download url to dest. Retries; refuses anything that is not a ZIP."""
    last = None
    for n in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=180) as r, open(dest, 'wb') as f:
                shutil.copyfileobj(r, f, 1 << 20)
            with open(dest, 'rb') as f:
                head = f.read(4)
            if head != b'PK\x03\x04':
                raise RuntimeError('Google Drive did not return a ZIP (probably a web page: '
                                   'file not shared with "Anyone with the link", or download quota reached)')
            return
        except Exception as e:  # noqa: BLE001 - report any failure, retry
            last = e
            if n < tries:
                time.sleep(10 * n)
    raise RuntimeError(f'download failed after {tries} tries: {last}')


def inspect_zip(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    with zipfile.ZipFile(path) as z:
        bad = z.testzip()                       # reads every file and checks CRC
        infos = [i for i in z.infolist() if not i.is_dir()]
    return {
        'sha256': h.hexdigest(),
        'size': os.path.getsize(path),
        'unpacked': sum(i.file_size for i in infos),
        'songs': sum(1 for i in infos if i.filename.lower().endswith(SONG_EXT)),
        'bad_member': bad,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['test-pack-001', 'all-packs'], required=True)
    ap.add_argument('--catalog', default='midi-library/catalog.json')
    ap.add_argument('--packs', default='midi-library/packs.json')
    ap.add_argument('--out-dir', default='generated')
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)

    catalog = json.load(open(a.catalog, encoding='utf-8'))
    live = {p['id']: p for p in json.load(open(a.packs, encoding='utf-8'))['packs']}
    cat = catalog['packs']
    if (len(cat) != catalog['total_packs'] or
            sum(c['song_count'] for c in cat) != catalog['total_songs']):
        sys.exit('catalog.json totals do not add up; stopping.')

    ids = [c['filename'][:-4] for c in cat]
    todo = ['midi_pack_001'] if a.mode == 'test-pack-001' else ids
    rows, failures, built = [], [], {}
    tmp = tempfile.mkdtemp(prefix='packs_')

    for c in cat:
        pid = c['filename'][:-4]
        if pid not in todo:
            continue
        url = live[pid]['url'] if pid in live else URL.format(c['file_id'])
        zp = os.path.join(tmp, c['filename'])
        problems, info = [], None
        try:
            download(url, zp)
            info = inspect_zip(zp)
            if info['bad_member']:
                problems.append(f'corrupt file inside ZIP: {info["bad_member"]}')
            if info['songs'] != c['song_count']:
                problems.append(f'has {info["songs"]} MIDI/KAR files, catalog says {c["song_count"]}')
            if pid in live and info['sha256'] != live[pid]['sha256']:
                problems.append('SHA-256 differs from the verified value already in packs.json')
        except Exception as e:  # noqa: BLE001
            problems.append(str(e))
        finally:
            if os.path.exists(zp):
                os.remove(zp)                    # keep the runner's disk small

        ok = not problems
        rows.append((pid, ok, info, problems))
        print(('OK   ' if ok else 'FAIL ') + pid, '; '.join(problems), flush=True)
        if not ok:
            failures.append(pid)
            continue
        if pid in live:
            built[pid] = live[pid]               # keep verified metadata exactly as is
        else:
            n = int(pid.rsplit('_', 1)[1])
            built[pid] = {
                'id': pid,
                'title': f'MIDI Pack {n:03d} ({c["song_count"]} songs)',
                'description': f'{c["song_count"]} MIDI songs',
                'url': url,
                'sha256': info['sha256'],
                'size': info['size'],
                'unpacked': info['unpacked'],
            }

    shutil.rmtree(tmp, ignore_errors=True)

    # In test mode the entry for Pack 048 is carried over unchanged (not downloaded).
    if not failures and a.mode == 'test-pack-001' and 'midi_pack_048' in live:
        built['midi_pack_048'] = live['midi_pack_048']

    # ---------- report ----------
    lines = ['# MIDI manifest build report', '', f'Mode: **{a.mode}**', '',
             '| Pack | Result | Songs | Size (bytes) | Problems |', '|---|---|---|---|---|']
    for pid, ok, info, pr in rows:
        lines.append(f'| {pid} | {"OK" if ok else "FAIL"} | {info["songs"] if info else "-"} | '
                     f'{info["size"] if info else "-"} | {"; ".join(pr) or "-"} |')

    result_name = None
    if failures:
        lines += ['', f'**NOT WRITTEN:** {len(failures)} pack(s) failed: {", ".join(failures)}.']
    else:
        out = [built[i] for i in ids if i in built]
        for p in out:
            assert isinstance(p['id'], str) and isinstance(p['title'], str), p
            assert p['url'].startswith('https://'), p['id']
            assert len(p['sha256']) == 64 and isinstance(p['size'], int) and p['size'] > 0, p['id']
        assert len({p['id'] for p in out}) == len(out), 'duplicate ids'
        songs = {c['filename'][:-4]: c['song_count'] for c in cat}
        total = sum(songs[p['id']] for p in out)
        if a.mode == 'all-packs':
            assert [p['id'] for p in out] == ids and len(out) == 48, 'not all 48 packs'
            assert total == catalog['total_songs'] == 47997, f'total is {total}'
            if 'midi_pack_048' in live:
                assert built['midi_pack_048'] == live['midi_pack_048'], 'Pack 048 changed'
            result_name = 'packs.json'
        else:
            result_name = 'packs.test.json'
        path = os.path.join(a.out_dir, result_name)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'packs': out}, f, indent=2)
            f.write('\n')
        json.load(open(path, encoding='utf-8'))      # re-parse check
        lines += ['', f'**WRITTEN:** `{result_name}` with {len(out)} pack(s), {total:,} songs. '
                      'The live midi-library/packs.json was not changed.']

    open(os.path.join(a.out_dir, 'report.md'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    print('\n'.join(lines[-2:]))
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
