#!/usr/bin/env python3
"""Stage Storm 4 US base parts, Update 1.2.0 and Ports123 DLC for NXNative."""
import hashlib, json, os, re, shutil, subprocess, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

GIB=1024**3
root=Path(os.environ["RUNNER_TEMP"])/"storm4-input"
base=root/"base"; update=root/"update"; dlc=root/"dlc"
for d in (base,update,dlc): d.mkdir(parents=True,exist_ok=True)
folder=os.environ["GOOGLE_DRIVE_FOLDER_ID"]
url=os.environ["STORM4_UPDATE_ARCHIVE_URL"].strip()
secret=os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON","").strip()
dlc_archive=Path(os.environ["STORM4_DLC_ARCHIVE"])
if not url: raise SystemExit("Missing Update 1.2.0 URL workflow input.")
if not secret: raise SystemExit("Missing GOOGLE_SERVICE_ACCOUNT_JSON secret.")
if not dlc_archive.is_file(): raise SystemExit("Ports123 DLC RAR was not downloaded.")
creds=service_account.Credentials.from_service_account_info(json.loads(secret),scopes=["https://www.googleapis.com/auth/drive.readonly"])
drive=build("drive","v3",credentials=creds,cache_discovery=False)

def inventory(fid):
    result=[]; todo=[fid]; seen=set()
    while todo:
        parent=todo.pop()
        if parent in seen: continue
        seen.add(parent); token=None
        while True:
            page=drive.files().list(q=f"'{parent}' in parents and trashed=false",pageSize=1000,pageToken=token,fields="nextPageToken,files(id,name,size,mimeType,md5Checksum,shortcutDetails)",corpora="allDrives",supportsAllDrives=True,includeItemsFromAllDrives=True).execute(num_retries=5)
            for x in page.get("files",[]):
                if x.get("mimeType")=="application/vnd.google-apps.folder": todo.append(x["id"])
                elif x.get("mimeType")=="application/vnd.google-apps.shortcut":
                    tid=(x.get("shortcutDetails") or {}).get("targetId")
                    if tid:
                        y=drive.files().get(fileId=tid,supportsAllDrives=True,fields="id,name,size,mimeType,md5Checksum").execute(num_retries=5)
                        if y.get("mimeType")=="application/vnd.google-apps.folder": todo.append(y["id"])
                        elif y.get("id"): result.append(y)
                else: result.append(x)
            token=page.get("nextPageToken")
            if not token: break
    return list({x["id"]:x for x in result}.values())

items=inventory(folder)
if not items: raise SystemExit("Google Drive base folder is empty or inaccessible.")
items=sorted(items,key=lambda z:z["name"].lower())
names=[Path(x["name"]).name for x in items]
if len(names)!=len(set(names)): raise SystemExit("Duplicate filenames in Google Drive folder; refusing ambiguous part set.")
for x in items:
    if not Path(x["name"]).name or Path(x["name"]).name in (".",".."): raise SystemExit("Unsafe Drive filename.")
    if int(x.get("size") or 0)<=0: raise SystemExit(f"Missing Drive file size: {x['name']}")
total=sum(int(x.get("size") or 0) for x in items)
free=shutil.disk_usage(root).free
need=max(35*GIB,total*2+8*GIB)
print(f"Drive files={len(items)}, source={total/GIB:.2f} GiB, free={free/GIB:.2f} GiB, required={need/GIB:.2f} GiB")
if free<need: raise SystemExit("Insufficient macOS runner disk space before base download.")

# Each worker owns its own Drive API client; google-api-python-client clients
# are not shared across threads. Four concurrent streams balance throughput
# against runner disk/network pressure. Override with STORM4_DOWNLOAD_WORKERS.
workers=max(1,min(8,int(os.environ.get("STORM4_DOWNLOAD_WORKERS","4"))))
def download_drive_file(x):
    name=Path(x["name"]).name
    target=base/name
    size=int(x["size"])
    worker_drive=build("drive","v3",credentials=creds,cache_discovery=False)
    req=worker_drive.files().get_media(fileId=x["id"],supportsAllDrives=True)
    with target.open("wb") as out:
        dl=MediaIoBaseDownload(out,req,chunksize=16*1024*1024)
        done=False
        while not done:
            status,done=dl.next_chunk(num_retries=5)
            if status: print(f"{name}: {int(status.progress()*100)}%",flush=True)
    if target.stat().st_size!=size:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"Drive size mismatch: {name}")
    if x.get("md5Checksum"):
        h=hashlib.md5()
        with target.open("rb") as f:
            for chunk in iter(lambda:f.read(8*1024*1024),b""): h.update(chunk)
        if h.hexdigest().lower()!=x["md5Checksum"].lower():
            target.unlink(missing_ok=True)
            raise RuntimeError(f"Drive MD5 mismatch: {name}")
    return target

downloaded=[]
print(f"Starting {len(items)} Google Drive downloads with {workers} parallel workers.",flush=True)
with ThreadPoolExecutor(max_workers=workers) as pool:
    futures={pool.submit(download_drive_file,x):x for x in items}
    try:
        for future in as_completed(futures):
            downloaded.append(future.result())
            print(f"Verified download {len(downloaded)}/{len(items)}: {downloaded[-1].name}",flush=True)
    except Exception:
        for pending in futures: pending.cancel()
        raise
downloaded.sort(key=lambda p:p.name.lower())

extract=base/"extracted"; extract.mkdir()
rar=[p for p in downloaded if re.search(r"\.rar(?:\.\d+)?$",p.name,re.I)]
archives=[p for p in downloaded if p.suffix.lower() in (".7z",".zip")]
if rar:
    def seq(p):
        m=re.search(r"\.part(\d+)\.rar$",p.name,re.I) or re.search(r"\.rar\.(\d+)$",p.name,re.I)
        return int(m.group(1)) if m else 0
    first=min(rar,key=lambda p:(seq(p),p.name.lower()))
    print(f"Extracting RAR volume set from {first.name}")
    subprocess.run(["7zz","x","-y","-bd",f"-o{extract}",str(first)],check=True)
elif archives:
    if len(archives)!=1: raise SystemExit(f"Ambiguous base archives: {[p.name for p in archives]}")
    subprocess.run(["7zz","x","-y","-bd",f"-o{extract}",str(archives[0])],check=True)
else:
    patterns=[re.compile(r"^(.*?)[._ -](\d{3,})\.part$",re.I),re.compile(r"^(.*?)[._ -](\d{3,})$",re.I),re.compile(r"^(.*?)\.part[._ -]?(\d+)$",re.I)]
    groups={}
    for p in downloaded:
        for pat in patterns:
            m=pat.fullmatch(p.name)
            if m: groups.setdefault(m.group(1),{})[int(m.group(2))]=p; break
    if len(groups)!=1: raise SystemExit(f"Expected one numbered base-part group; found {list(groups)}")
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
    subprocess.run(["7zz","x","-y","-bd",f"-o{extract}",str(merged)],check=True)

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
    subprocess.run(["7zz","x","-y","-bd",f"-o{dest}",str(archive)],check=True)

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
