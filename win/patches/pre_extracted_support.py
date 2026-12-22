#!/usr/bin/env python3
"""Runtime overlay for building an IPA from an already-extracted NXNative game tree.

This edits only the checked-out upstream Windows driver in the Actions workspace.
It leaves the upstream repository/ref unchanged and installs the adapter at runtime.
"""
from pathlib import Path
import sys

target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
if target is None or not target.is_file():
    raise SystemExit("usage: pre_extracted_support.py <NXNativeWindows>/win/build_ipa_windows.py")

source = target.read_text(encoding="utf-8")
marker = "    sys.argv[0] = str(REPO / 'scripts/build_ipa_from_nsp.py')\n"
if source.count(marker) != 1:
    raise SystemExit("Upstream Windows driver layout changed; refusing to apply the pre-extracted overlay.")

injection = r'''
    # Force Python's own streams to UTF-8; Windows console encoding alone is not enough.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, OSError):
            pass

    # NXNative overlay: consume an existing extraction without scanning or extracting NSP/XCI packages.
    if '--pre-extracted' in sys.argv or any(a.startswith('--pre-extracted=') for a in sys.argv):
        def _take_option(name):
            for i, value in enumerate(sys.argv[1:], 1):
                if value == name:
                    if i + 1 >= len(sys.argv): raise BuildError(f'{name} needs a value')
                    result = sys.argv[i + 1]
                    del sys.argv[i:i + 2]
                    return result
                if value.startswith(name + '='):
                    result = value.split('=', 1)[1]
                    del sys.argv[i]
                    return result
            return None

        _pre_dir = Path(_take_option('--pre-extracted')).expanduser().resolve()
        _title_text = _take_option('--title-id')
        if not _title_text: raise BuildError('--title-id is required with --pre-extracted')
        try: _title_id = int(_title_text.removeprefix('0x'), 16)
        except ValueError as e: raise BuildError(f'invalid --title-id: {_title_text}') from e
        _package = None
        for i, value in enumerate(sys.argv[1:], 1):
            if value == '--package' and i + 1 < len(sys.argv): _package = sys.argv[i + 1]; break
            if value.startswith('--package='): _package = value.split('=', 1)[1]; break
        if not _package or _pre_dir.name != _package:
            raise BuildError(f'--package must exactly match the extracted directory name ({_pre_dir.name!r})')
        _required = (_pre_dir / 'ExeFS' / 'main', _pre_dir / 'ExeFS' / 'main.npdm',
                    _pre_dir / 'control.nacp', _pre_dir / 'RomFS.img')
        _missing = [str(p) for p in _required if not p.is_file() or p.stat().st_size == 0]
        if _missing: raise BuildError('pre-extracted game tree is incomplete: ' + '; '.join(_missing))

        # Force a fresh provisional profile from this exact extraction, even if a repository profile exists.
        if '--provisional' not in sys.argv and not any(a.startswith('--provisional=') for a in sys.argv):
            sys.argv.append('--provisional')
        os.environ['NXW_PREEXTRACTED_DIR'] = str(_pre_dir)
        os.environ['NXW_PREEXTRACTED_TITLE_ID'] = f'{_title_id:016X}'
        os.environ['NXW_PREEXTRACTED_VERSION'] = _package

        def _pre_scan(_nsp_dir):
            return _title_id, {'base': _pre_dir, 'updates': [], 'dlc': []}

        def _pre_survey(nsp_dir, app, fam, keys, repo, py, env):
            # profile_guess reads the real ExeFS modules and the real RomFS.img directly.
            facts = up.pg.facts_of(_pre_dir / 'ExeFS', up.rfs.source(_pre_dir))
            program = facts.get('program')
            if program is None:
                raise BuildError('main.npdm did not yield a program ID; refusing to write a profile for an unverified extraction')
            if int(program) != _title_id:
                raise BuildError(f'extracted NPDM program ID {int(program):016X} does not match requested title ID {_title_id:016X}')
            if 'main' not in facts.get('mods', {}):
                raise BuildError('profile survey did not find the main code module in the extracted ExeFS')
            survey_dir = Path(nsp_dir) / f'{app:016X}_survey'
            survey_dir.mkdir(parents=True, exist_ok=True)
            survey_file = survey_dir / 'survey.md'
            display = up.nacp.version(_pre_dir / 'control.nacp') or '?'
            name = up.nacp.name(_pre_dir / 'control.nacp') or ''
            survey_file.write_text(
                '# Pre-extracted build survey\n\n'
                f'- title ID: {app:016X}\n'
                f'- package directory: {_package}\n'
                f'- NACP display version: {display}\n'
                f'- NPDM program ID: {int(program):016X}\n'
                '- source: prepared ExeFS and RomFS.img; no NSP/XCI scan or extraction\n',
                encoding='utf-8')
            return {'F': facts, 'name': name, 'display': display, 'version': _package}

        def _pre_extract_bytes(_picks, _clones):
            return 0

        def _pre_build_nx_extract(_repo, _work, _logs, _env):
            # A dummy handle: the patched extract() below returns the existing version directory.
            return _pre_dir

        def _pre_extract(_nx, _keys, _ex, _name, _base, _upd, _cmp_dir, _logs, _g):
            return _pre_dir

        up.scan_nsps = _pre_scan
        up.decompress_nsz = lambda nsp_dir, app, fam, keys, env: fam
        up.survey = _pre_survey
        up.nsp_versions = lambda fam, builds: {_package: None}
        up.pick_nsps = lambda fam, have, versions: {v: (_pre_dir, None) for v in versions}
        up.extract_bytes = _pre_extract_bytes
        up.build_nx_extract = _pre_build_nx_extract
        up.extract = _pre_extract
        up.extract_aoc = lambda nx, keys, repo, work, app, fam, logs: None
        print(f'[NXNative overlay] Using prepared extraction {_pre_dir}; package scan and base extraction are bypassed.')
'''
source = source.replace(marker, injection + "\n" + marker)
target.write_text(source, encoding="utf-8", newline="\\n")

# The upstream UE decode stage is selected from the survey's generic Unreal-pak
# count. For a pak that has inline shaders but no shared .ushaderbytecode archive,
# uepak.job() correctly returns an empty archive list; that is not a build error.
# Confirm the inline pak path and let shader_split.py scan those packages later.
build_script = target.parent.parent / "scripts" / "build_ipa_from_nsp.py"
if not build_script.is_file():
    raise SystemExit(f"Upstream IPA build script is missing: {build_script}")
build_source = build_script.read_text(encoding="utf-8")
old_decode_error = "        if not listing: raise BuildError(f'the RomFS has Unreal paks, but none under {rfs.source(d)} holds a shader code archive: where the shaders are has to be found first')"
new_decode_error = """        if not listing:
            inline_paks = uepak.unreal_paks(str(rfs.source(d)), inline=True, mains=[str(d / 'ExeFS/main')])
            if inline_paks:
                say(f'{v}: no shared shader archives; {len(inline_paks)} pak(s) contain inline Unreal shaders, which the shader split will scan directly')
                continue
            raise BuildError(f'the RomFS has Unreal paks, but none under {rfs.source(d)} holds a shader code archive or a recognized inline shader source')
"""
if build_source.count(old_decode_error) != 1:
    raise SystemExit("Upstream UE decode error block changed; refusing to patch an unverified build script.")
build_source = build_source.replace(old_decode_error, new_decode_error)
compile(build_source, str(build_script), "exec")
build_script.write_text(build_source, encoding="utf-8", newline="\\n")
print(f"Applied inline Unreal shader fallback to {build_script}")
print(f"Applied pre-extracted support overlay to {target}")
