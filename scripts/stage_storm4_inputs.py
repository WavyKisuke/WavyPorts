#!/usr/bin/env python3
"""Stage Storm 4 US base parts, Update 1.2.0 and Ports123 DLC for NXNative."""
import hashlib, os, re, shutil, subprocess, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import gdown

# Ubuntu images expose 7-Zip as either 7zz, 7z, or 7za.
SEVEN_ZIP = os.environ.get("STORM4_7ZIP", "").strip()
if not SEVEN_ZIP:
    SEVEN_ZIP = next((shutil.which(name) for name in ("7zz", "7z", "7za") if shutil.which(name)), "")
if not SEVEN_ZIP or not Path(SEVEN_ZIP).is_file():
    raise SystemExit("7-Zip executable not found. Install 7zip/p7zip-full and set STORM4_7ZIP.")
print(f"Using 7-Zip executable: {SEVEN_ZIP}", flush=True)

GIB=1024**3
root=Path(os.environ["RUNNER_TEMP"])/"storm4-input"
base=root/"base"; update=root/"update"; dlc=root/"dlc"
for d in (base,update,dlc): d.mkdir(parents=True,exist_ok=True)
folder_url=os.environ["GOOGLE_DRIVE_FOLDER_URL"].strip()
url=os.environ["STORM4_UPDATE_ARCHIVE_URL"].strip()
dlc_archive=Path(os.environ["STORM4_DLC_ARCHIVE"])
if not url: raise SystemExit("Missing Update 1.2.0 URL workflow input.")
if not folder_url.startswith("https://drive.google.com/drive/folders/"):
    raise SystemExit("GOOGLE_DRIVE_FOLDER_URL must be a public Google Drive folder URL.")
if not dlc_archive.is_file(): raise SystemExit("Ports123 DLC RAR was not downloaded.")

# Public folder listing; no Google API key or service-account credentials.
entries=gdown.download_folder(url=folder_url, output=str(base), quiet=True,
                              use_cookies=False, skip_download=True)
if not entries: raise SystemExit("Public Google Drive folder is empty or inaccessible.")
files=[]
for entry in entries:
    rel=Path(entry.path)
    if (not rel.parts or rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts)):
        raise SystemExit(f"Unsafe Google Drive relative path: {entry.path}")
    files.append((entry,rel))
paths=[rel.as_posix() for _,rel in files]
if len(paths)!=len(set(paths)):
    duplicates=sorted({p for p in paths if paths.count(p)>1})
    raise SystemExit(f"Duplicate relative paths in public Google Drive folder; refusing ambiguous files: {duplicates}")
free=shutil.disk_usage(root).free
print(f"Public Drive files={len(files)}, free space={free/GIB:.2f} GiB")
if free<35*GIB:
    raise SystemExit("At least 35 GiB free is required before downloading Storm 4 base parts.")

workers=max(1,min(4,int(os.environ.get("STORM4_DOWNLOAD_WORKERS","2"))))
def download_public_file(pair):
    entry,rel=pair
    target=base/rel
    target.parent.mkdir(parents=True,exist_ok=True)
    last_error=None
    # Drive can transiently reject simultaneous large-file requests. Retry the
    # individual file with a fresh request and increasing cooldown; never keep
    # a partial/HTML confirmation page as an archive volume.
    for attempt in range(1,6):
        try:
            target.unlink(missing_ok=True)
            ok=gdown.download(id=entry.id, output=str(target), quiet=False,
                              use_cookies=False, resume=False, retries=2)
            if ok and target.is_file() and target.stat().st_size>0:
                with target.open("rb") as stream:
                    signature=stream.read(16)
                if signature.lstrip().lower().startswith((b"<!doctype",b"<html",b"<?xml")):
                    raise RuntimeError("Google Drive returned an HTML confirmation/error page instead of file data")
                return target
            raise RuntimeError("gdown returned no complete file")
        except Exception as exc:
            last_error=exc
            target.unlink(missing_ok=True)
            if attempt<5:
                delay=min(120,15*(2**(attempt-1)))
                print(f"Google Drive download retry {attempt}/5 for {rel} (file id {entry.id}) after {type(exc).__name__}: {exc}; waiting {delay}s",flush=True)
                time.sleep(delay)
    raise RuntimeError(f"Google Drive download failed after 5 attempts: {rel} (file id {entry.id}): {last_error}") from last_error

downloaded=[]
print(f"Starting {len(files)} public Google Drive downloads with {workers} parallel workers.",flush=True)
with ThreadPoolExecutor(max_workers=workers) as pool:
    futures={pool.submit(download_public_file,item):item for item in files}
    try:
        for future in as_completed(futures):
            downloaded.append(future.result())
            print(f"Downloaded {len(downloaded)}/{len(files)}: {downloaded[-1].name}",flush=True)
    except Exception:
        for pending in futures: pending.cancel()
        raise
downloaded.sort(key=lambda p:p.relative_to(base).as_posix().lower())

extract=base/"extracted"; extract.mkdir()
rar=[p for p in downloaded if re.search(r"\.rar(?:\.\d+)?$",p.name,re.I)]
archives=[p for p in downloaded if p.suffix.lower() in (".7z",".zip")]
if rar:
    if len({p.parent for p in rar}) != 1:
        raise SystemExit(f"Multiple RAR volume directories found: {sorted({str(p.parent) for p in rar})}")
    def seq(p):
        m=re.search(r"\.part(\d+)\.rar$",p.name,re.I) or re.search(r"\.rar\.(\d+)$",p.name,re.I)
        return int(m.group(1)) if m else 0
    first=min(rar,key=lambda p:(seq(p),p.name.lower()))
    print(f"Extracting RAR volume set from {first.name}")
    subprocess.run([SEVEN_ZIP,"x","-y","-bd",f"-o{extract}",str(first)],check=True)
elif archives:
    if len(archives)!=1: raise SystemExit(f"Ambiguous base archives: {[p.name for p in archives]}")
    subprocess.run([SEVEN_ZIP,"x","-y","-bd",f"-o{extract}",str(archives[0])],check=True)
else:
    patterns=[re.compile(r"^(.*?)[._ -](\d{3,})\.part$",re.I),re.compile(r"^(.*?)[._ -](\d{3,})$",re.I),re.compile(r"^(.*?)\.part[._ -]?(\d+)$",re.I)]
    groups={}
    for p in downloaded:
        for pat in patterns:
            m=pat.fullmatch(p.name)
            if m: groups.setdefault((p.parent,m.group(1)),{})[int(m.group(2))]=p; break
    if len(groups)!=1: raise SystemExit(f"Expected one numbered base-part group; found {[(str(parent),prefix) for parent,prefix in groups]}")
    parts=next(iter(groups.values())); nums=sorted(parts); start=nums[0]
    if start not in (0,1) or nums!=list(range(start,start+len(nums))): raise SystemExit(f"Missing/nonconsecutive base parts: {nums}")
    merged=base/"Storm4-base-merged"
    with merged.open("wb") as out:
        for n in nums:
            with parts[n].open("rb") as f: shutil.copyfileobj(f,out,8*1024*1024)
    with merged.open("rb") as check: magic=check.read(8)
    if magic.startswith(b"Rar!"): merged=merged.with_suffix(".rar")
    elif magic[:2]==b"7z": merged=merged.with_suffix(".7z")
    elif magic[:2]==b"PK": merged=merged.with_suffix(".zip")
    else: raise SystemExit(f"Reassembled base archive has an unknown header: {magic!r}")
    subprocess.run([SEVEN_ZIP,"x","-y","-bd",f"-o{extract}",str(merged)],check=True)

packages=sorted(p for p in extract.rglob("*") if p.is_file() and p.suffix.lower() in (".nsp",".nsz"))
if not packages:
    chunks={}
    for p in extract.rglob("*"):
        m=re.fullmatch(r"(.+\.nsp)\.(\d{3,})",p.name,re.I) if p.is_file() else None
        if m: chunks.setdefault(m.group(1),{})[int(m.group(2))]=p
    if len(chunks)==1:
        parts=next(iter(chunks.values())); nums=sorted(parts); start=nums[0]
        if start not in (0,1) or nums!=list(range(start,start+len(nums))): raise SystemExit(f"Missing NSP chunks: {nums}")
        merged=base/"Storm4-US-base.nsp"
        with merged.open("wb") as out:
            for n in nums:
                with parts[n].open("rb") as f: shutil.copyfileobj(f,out,8*1024*1024)
        packages=[merged]
if len(packages)!=1: raise SystemExit(f"Expected one base NSP/NSZ after extraction; found {[p.name for p in packages]}")
base_pkg=packages[0]
with base_pkg.open("rb") as f:
    if f.read(4) not in (b"PFS0",b"NSZ0"): raise SystemExit("Base package has invalid NSP/NSZ header.")
base_out=root/f"Storm4-US-base{base_pkg.suffix.lower()}"; shutil.move(str(base_pkg),base_out); shutil.rmtree(base)
print(f"Verified reassembled base: {base_out.name} ({base_out.stat().st_size/GIB:.2f} GiB)")

def fetch(url,dest):
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req,timeout=90) as src,dest.open("wb") as out: shutil.copyfileobj(src,out,8*1024*1024)
    if dest.stat().st_size<1024: raise SystemExit(f"Archive download too small: {dest.name}")
def extract_rar(archive,dest):
    dest.mkdir(parents=True,exist_ok=True)
    subprocess.run([SEVEN_ZIP,"x","-y","-bd",f"-o{dest}",str(archive)],check=True)

upd_archive=update/"Storm4-Update-1.2.0.rar"; fetch(url,upd_archive)
upd_extract=update/"extracted"; extract_rar(upd_archive,upd_extract)
upd_pkgs=sorted(p for p in upd_extract.rglob("*") if p.is_file() and p.suffix.lower() in (".nsp",".nsz"))
if len(upd_pkgs)!=1: raise SystemExit(f"Expected one update NSP/NSZ, found {[p.name for p in upd_pkgs]}")
with upd_pkgs[0].open("rb") as f:
    if f.read(4) not in (b"PFS0",b"NSZ0"): raise SystemExit("Update package has invalid header.")
shutil.move(str(upd_pkgs[0]),root/f"Storm4-US-update-1.2.0{upd_pkgs[0].suffix.lower()}"); shutil.rmtree(update)

dlc_extract=dlc/"extracted"; extract_rar(dlc_archive,dlc_extract)
dlc_pkgs=sorted(p for p in dlc_extract.rglob("*") if p.is_file() and p.suffix.lower() in (".nsp",".nsz"))
if not dlc_pkgs: raise SystemExit("Ports123 DLC archive contains no NSP/NSZ packages.")
for i,p in enumerate(dlc_pkgs,1):
    with p.open("rb") as f:
        if f.read(4) not in (b"PFS0",b"NSZ0"): raise SystemExit(f"Invalid DLC package header: {p.name}")
    shutil.move(str(p),root/f"Storm4-US-DLC-{i:02d}{p.suffix.lower()}")

shutil.rmtree(dlc)
keys=Path(os.environ["PROD_KEYS_FILE"])
if not keys.is_file() or not keys.stat().st_size: raise SystemExit("prod.keys is missing or empty.")
shutil.copy2(keys,root/"prod.keys")
print("STORM4_INPUT_READY")
for p in sorted(root.glob("*")):
    if p.is_file(): print(f"{p.name}: {p.stat().st_size:,} bytes")
