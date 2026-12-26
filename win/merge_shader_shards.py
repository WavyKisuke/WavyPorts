#!/usr/bin/env python3
# Merge shader-shard artifacts into a staged build's shader folder (universal-ipa.yml matrix sharding).
# Each shard job uploads its <title>_build/shader/{cache,ios} as one artifact; the final job downloads them
# side by side and runs this to fold them into its own shader/{cache,ios} before the full build, which then
# restores every shader from the merged CAS, stamps the libraries and packs.
# Most files are content-addressed (CAS digests, MSL-keyed metallibs, per-key index/outputs), and a shader
# duplicated into another shard (a paired pixel shader, for vs_pad) should compile byte-identically, so
# duplicates normally fold. They do not always: Guilty Gear universal run #15 (Linux shards=4) had all four
# shards succeed, then the merge died on cache/b-<chain>/1d4555c3e67541fc_b.json, whose bytes two shards
# disagreed on. A reflection JSON is not pure content: beside the bindings it carries the compiler identity
# (chain_metal / chain_compiler, dmsh_mtlcache.with_compiler) and the side-variant metadata (fetch / vin /
# pull) that a shard only writes when that variant's compile succeeded there, so two honest shards can
# disagree without either being wrong -- and picking one could pair a reflection with the other shard's
# metallib. So a conflict never picks a side: the whole shader key is dropped from the merge (its b-<chain>/
# and ios/ outputs, its CAS index and CAS outputs, and any copy the final job already had restored), and
# the final full build recompiles that one shader from its record, which costs seconds. The same applies to
# a conflicted CAS entry keyed by digest alone (metallib / variant caches): drop it, the final build remakes
# it. A conflict anywhere else is still an error. JSON that differs only in formatting or key order folds.
# Skipped outright: the partial build report (_b_build.json, one per shard), the reuse keys (b-<chain>.key),
# the library stamp (inputs.tsv) and the Metal-cache fill stamp (filled.json, whose keys name the shard
# runner's own paths) -- a shard does not write the first two, and the final full build rewrites all four.
# The newer pipeline packs each shard's outputs into one-file containers instead of loose per-key files:
# cache/b-<chain>.img and ios/b-<chain>.img (shader_lib.py, that shard's subset of the library) and
# cache/cas-<chain>.db (shader_cache.py, that shard's compile cache). Every shard writes the same three
# paths with different bytes, so they are unioned entry by entry, never byte-compared: library entries by
# name, CAS entries by name/blob hash (Store.take). A name two shards disagree on drops its whole shader
# (key and CAS digest) exactly as a loose-file conflict does; a digest-only CAS entry drops alone. The
# final full build then restores the union from the CAS and recompiles only what was dropped -- dropping
# the containers whole instead would lose every shard compile, and picking one shard's would lose the rest.
# (WavyPorts run #9: all four shards succeeded, then this merge died on cache/b-<chain>.img.)
# Usage: merge_shader_shards.py <shader dir> <shard artifact dir>...
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dm/tools'))
import romfs          # reading the library images' entries in place
import shader_cache   # the CAS one-file store (Store.take unions another file's entries)
import shader_lib     # writing the merged library image

SKIP_NAMES = {'_b_build.json', 'inputs.tsv', 'filled.json'}
SKIP_SUFFIXES = ('.key', '.img.part', '.db-wal', '.db-shm', '.db-journal')
_SPECIAL = re.compile(r'(?:cache|ios)/b-[0-9a-f]{12}\.img|cache/(?:cas-[0-9a-f]{12}|cas)\.db')
_KEY = re.compile(r'([0-9a-f]{16})_')          # a shader key at the start of an output file name
_KEY_GENERIC = re.compile(r'([^_]+)_b(?:[._]|$)')   # the same, for synthetic names in tests


def _rel(shard, src):
    rel = src.relative_to(shard)
    # upload-artifact's common-ancestor stripping may keep <title>_build/shader/ above cache/ios
    if 'shader' in rel.parts:
        rel = Path(*rel.parts[rel.parts.index('shader') + 1:])
    return rel


def _key_of(rel):
    """The shader key a merged file belongs to, or None (a CAS digest entry, a stamp, ...)"""
    if len(rel.parts) >= 4 and rel.parts[1:3] == ('cas', 'index'):
        return rel.stem
    m = _KEY.match(rel.name) or _KEY_GENERIC.match(rel.name)
    return m.group(1) if m else None


def _digest_of(rel):
    """The CAS digest folder a merged file sits in (cache/cas/shader/<digest>/...), or None"""
    if len(rel.parts) >= 5 and rel.parts[1:3] == ('cas', 'shader'):
        return rel.parts[3]
    return None


def _same_json(a, b):
    try:
        return json.loads(a) == json.loads(b)
    except ValueError:
        return False


def _diff_note(rel, copies):
    """What differed, for the log: differing top-level JSON fields by name (never values), else sizes"""
    if rel.suffix == '.json':
        try:
            dicts = [json.loads(c) for c in copies]
        except ValueError:
            dicts = []
        if dicts and all(isinstance(d, dict) for d in dicts):
            fields = sorted({k for d in dicts for k in d if any(d.get(k) != dicts[0].get(k) for d in dicts)})
            if fields:
                return 'differing fields: ' + ', '.join(fields)
    return 'sizes: ' + ', '.join(str(len(c)) for c in copies)


def _is_special(rel):
    """A one-file container every shard writes at the same path: library image or CAS database"""
    return bool(_SPECIAL.fullmatch(rel.as_posix()))


def _img_entries(path):
    """{entry name: source path inside the image} of a library image, stamps/reports left out"""
    img = romfs.Image(path)
    return {name: os.path.join(path, name) for name, _ in img.children(0) if name not in SKIP_NAMES}


def _db_hashes(path):
    """{CAS entry name: blob hash} of a cas-<chain>.db, read without opening it for writing"""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        return dict(db.execute('SELECT e.name, b.hash FROM entry e JOIN blob b ON b.id = e.blob'))
    finally:
        db.close()


def merge(shader_dir, shard_dirs):
    """Fold every shard artifact (each holding cache/ and/or ios/) into shader_dir; returns files copied"""
    shader_dir = Path(shader_dir)
    entries = {}   # rel -> [src, ...] in shard order
    for shard in shard_dirs:
        shard = Path(shard)
        for src in sorted(p for p in shard.rglob('*') if p.is_file()):
            rel = _rel(shard, src)
            if not rel.parts or rel.parts[0] not in ('cache', 'ios') or src.name in SKIP_NAMES or src.name.endswith(SKIP_SUFFIXES):
                continue
            entries.setdefault(rel, []).append(src)
    special = {rel: srcs for rel, srcs in entries.items() if _is_special(rel)}
    loose = {rel: srcs for rel, srcs in entries.items() if rel not in special}

    # A loose rel only needs its bytes read when a duplicate or an already-restored copy could disagree
    # with it; the rest copy straight over. Conflicted shader keys (and digest-only CAS entries) drop whole.
    dropped_keys, dropped_rels, notes = set(), set(), []
    for rel, srcs in sorted(loose.items()):
        dst = shader_dir / rel
        if len(srcs) == 1 and not dst.exists():
            continue
        copies = ([dst.read_bytes()] if dst.exists() else []) + [s.read_bytes() for s in srcs]
        if len({hashlib.sha256(c).digest() for c in copies}) == 1:
            continue
        if rel.suffix == '.json' and all(_same_json(copies[0], c) for c in copies[1:]):
            continue
        key = _key_of(rel)
        if key is not None:
            if key not in dropped_keys:
                notes.append(f'[merge] conflicting shard file {rel} ({_diff_note(rel, copies)}): '
                             f'dropping shader {key} from the merge, the final build recompiles it')
            dropped_keys.add(key)
        elif len(rel.parts) >= 3 and rel.parts[1] == 'cas':
            dropped_rels.add(rel)
            notes.append(f'[merge] conflicting shard file {rel} ({_diff_note(rel, copies)}): '
                         'dropping it from the merge, the final build remakes it')
        else:
            raise SystemExit(f'[merge] conflicting shard file {rel}: shards disagree on its bytes, refusing to pick one')

    # The containers, planned before anything is written: union by entry name, a name shards disagree on
    # drops its shader (or itself, when digest-only), exactly as a loose conflict does. An already-restored
    # copy in shader_dir is one more source, so a restored entry can conflict and drop too.
    img_plans = {}    # rel -> {entry name: source path}
    dropped_img_names = set()   # (rel, entry name) with no shader key to drop by
    for rel, srcs in sorted(special.items()):
        if rel.suffix != '.img':
            continue
        dst = shader_dir / rel
        sources = ([dst] if dst.exists() else []) + srcs
        by_name = {}
        for src in sources:
            for name, path in _img_entries(src).items():
                by_name.setdefault(name, []).append(path)
        plan = {}
        for name, paths in sorted(by_name.items()):
            if len(paths) > 1:
                copies = [romfs.open(p, 'rb').read() for p in paths]
                if len({hashlib.sha256(c).digest() for c in copies}) > 1 and not (
                        name.endswith('.json') and all(_same_json(copies[0], c) for c in copies[1:])):
                    key = _key_of(Path(name))
                    if key is not None:
                        if key not in dropped_keys:
                            notes.append(f'[merge] conflicting shard file {rel} entry {name} ({_diff_note(Path(name), copies)}): '
                                         f'dropping shader {key} from the merge, the final build recompiles it')
                        dropped_keys.add(key)
                    else:
                        dropped_img_names.add((rel, name))
                        notes.append(f'[merge] conflicting shard file {rel} entry {name} ({_diff_note(Path(name), copies)}): '
                                     'dropping it from the merge, the final build remakes it')
                    continue
            plan[name] = paths[0]
        img_plans[rel] = plan

    db_plans = {}     # rel -> [src, ...] to take into the destination store
    dropped_digests, dropped_db_names = set(), {'metallib/filled.json'}
    for rel, srcs in sorted(special.items()):
        if rel.suffix != '.db':
            continue
        dst = shader_dir / rel
        sources = ([dst] if dst.exists() else []) + srcs
        hashes = {}
        for src in sources:
            for name, digest in _db_hashes(src).items():
                hashes.setdefault(name, set()).add(digest)
        for name, digests in sorted(hashes.items()):
            if len(digests) < 2 or name.startswith('stage/'):
                continue   # stage/ is a shard's in-flight outputs, already published into its library image
            parts = name.split('/')
            if len(parts) >= 3 and parts[0] == 'shader':
                if parts[1] not in dropped_digests:
                    notes.append(f'[merge] conflicting shard file {rel} entry {name}: dropping CAS digest '
                                 f'{parts[1][:12]} from the merge, the final build recompiles it')
                dropped_digests.add(parts[1])
            elif len(parts) == 2 and parts[0] == 'index':
                key = Path(parts[1]).stem
                if key not in dropped_keys:
                    notes.append(f'[merge] conflicting shard file {rel} entry {name}: dropping shader {key} '
                                 'from the merge, the final build recompiles it')
                dropped_keys.add(key)
            else:
                dropped_db_names.add(name)
                notes.append(f'[merge] conflicting shard file {rel} entry {name}: dropping it from the merge, '
                             'the final build remakes it')
        # A dropped shader's CAS entries go whole, or a restore could still find half of it: every digest
        # holding one of its files, and its index entry.
        for name in hashes:
            parts = name.split('/')
            if len(parts) >= 4 and parts[0] == 'shader' and _key_of(Path(parts[-1])) in dropped_keys:
                dropped_digests.add(parts[1])
        dropped_db_names |= {f'index/{key}.json' for key in dropped_keys}
        db_plans[rel] = srcs
    for note in notes:
        print(note)

    # The CAS digest folders of dropped keys go too, or a restore could still find half a shader. The index
    # copies name the digest; a restored index in shader_dir may be the only copy left to read it from.
    for key in dropped_keys:
        index = Path('cache/cas/index') / f'{key}.json'
        for src in loose.get(index, []) + ([shader_dir / index] if (shader_dir / index).exists() else []):
            try:
                dropped_digests.add(json.loads(src.read_bytes())['digest'])
            except (ValueError, KeyError, TypeError):
                pass
    for rel in loose:
        if _digest_of(rel) in dropped_digests and _key_of(rel) is not None:
            dropped_keys.add(_key_of(rel))

    def dropped(rel):
        return rel in dropped_rels or _key_of(rel) in dropped_keys or _digest_of(rel) in dropped_digests

    # Remove already-restored copies of dropped loose files, so the final build cannot restore a
    # conflicted shader. The containers are rewritten below without the dropped entries.
    if shader_dir.is_dir():
        for dst in sorted(p for p in shader_dir.rglob('*') if p.is_file()):
            rel = dst.relative_to(shader_dir)
            if not _is_special(rel) and dropped(rel):
                dst.unlink()

    copied = 0
    for rel, srcs in sorted(loose.items()):
        if dropped(rel):
            continue
        dst = shader_dir / rel
        if dst.exists():
            continue   # identical, or JSON-equal, to a shard copy (checked above)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(srcs[0], dst)
        copied += 1

    for rel, plan in sorted(img_plans.items()):
        dst = shader_dir / rel
        files = {name: path for name, path in plan.items()
                 if _key_of(Path(name)) not in dropped_keys and (rel, name) not in dropped_img_names}
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not files:
            if dst.exists():
                dst.unlink()   # every entry dropped: no library, the final build recompiles from the CAS
            continue
        shader_lib.write(files, str(dst))   # never a plain copy: stamps/reports of a shard stay out
        copied += 1
        print(f'[merge] {rel}: {len(files)} library entries unioned from {len(special[rel])} shard(s)')

    for rel, srcs in sorted(db_plans.items()):
        dst = shader_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        store = shader_cache.Store(dst, say=lambda line: print(f'[merge] {line}'))
        try:
            taken = sum(store.take(src, '') for src in srcs)
            store.delete_prefix('stage/')
            for digest in sorted(dropped_digests):
                store.delete_prefix(f'shader/{digest}/')
        finally:
            store.close()
        if dropped_db_names:
            db = sqlite3.connect(dst)
            try:
                with db:
                    db.executemany('DELETE FROM entry WHERE name = ?', ((n,) for n in sorted(dropped_db_names)))
                    db.execute('DELETE FROM blob WHERE id NOT IN (SELECT blob FROM entry)')
            finally:
                db.close()
        print(f'[merge] {rel}: {taken} CAS entries unioned from {len(srcs)} shard(s)')
        copied += 1
    return copied

def main(argv):
    if len(argv) < 3:
        raise SystemExit('usage: merge_shader_shards.py <shader dir> <shard artifact dir>...')
    copied = merge(argv[1], argv[2:])
    if not copied:
        raise SystemExit('[merge] no shard files merged: the shard artifacts hold no shader/cache or shader/ios files')
    print(f'[merge] {copied} shard file(s) merged into {argv[1]}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
