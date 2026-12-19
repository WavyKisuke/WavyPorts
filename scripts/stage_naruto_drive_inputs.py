#!/usr/bin/env python3
"""Stage Naruto base, update and DLC packages from Google Drive for build_ipa_from_nsp.py."""
import json, os, re, shutil, zipfile
from pathlib import Path, PurePosixPath
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

GIB = 1024 ** 3
ROOT = Path(os.environ["RUNNER_TEMP"]) / "naruto-input"
BASE_FOLDER = os.environ["GOOGLE_DRIVE_FOLDER_ID"]
UPDATE_FOLDER = os.environ["NARUTO_UPDATE_DRIVE_FOLDER_ID"].strip()
m = re.search(r"/folders/([A-Za-z0-9_-]+)", UPDATE_FOLDER)
if m:
    UPDATE_FOLDER = m.group(1)
if not UPDATE_FOLDER:
    raise SystemExit("Set the update Google Drive folder link or ID in the workflow dispatch input.")
raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
if not raw:
    raise SystemExit("Missing GOOGLE_SERVICE_ACCOUNT_JSON Actions secret.")
creds = service_account.Credentials.from_service_account_info(
    json.loads(raw), scopes=["https://www.googleapis.com/auth/drive.readonly"])
drive = build("drive", "v3", credentials=creds, cache_discovery=False)
ROOT.mkdir(parents=True, exist_ok=True)

def list_folder(folder_id):
    """List all files below a Drive folder, including nested folders and shared-drive items.

    Drive's default user corpus can omit items in shared drives. Search all accessible
    drives explicitly, walk nested folders, and resolve Drive shortcuts so a split
    package is not silently treated as incomplete just because its parts are nested.
    """
    items, pending, visited_folders, seen_files = [], [folder_id], set(), set()
    while pending:
        current = pending.pop()
        if current in visited_folders:
            continue
        visited_folders.add(current)
        token = None
        while True:
            page = drive.files().list(
                q=f"'{current}' in parents and trashed = false", pageSize=1000,
                pageToken=token,
                fields="nextPageToken,files(id,name,size,mimeType,md5Checksum,shortcutDetails)",
                corpora="allDrives", supportsAllDrives=True, includeItemsFromAllDrives=True
            ).execute(num_retries=5)
            for item in page.get("files", []):
                mime = item.get("mimeType")
                if mime == "application/vnd.google-apps.folder":
                    pending.append(item["id"])
                    continue
                if mime == "application/vnd.google-apps.shortcut":
                    target_id = (item.get("shortcutDetails") or {}).get("targetId")
                    if not target_id:
                        print(f"Skipping Drive shortcut without target: {item.get('name')}")
                        continue
                    target = drive.files().get(
                        fileId=target_id,
                        fields="id,name,size,mimeType,md5Checksum",
                        supportsAllDrives=True
                    ).execute(num_retries=5)
                    if target.get("mimeType") == "application/vnd.google-apps.folder":
                        pending.append(target["id"])
                        continue
                    item = target
                if item.get("id") not in seen_files:
                    seen_files.add(item.get("id"))
                    items.append(item)
            token = page.get("nextPageToken")
            if not token:
                break
    print(f"Drive inventory for folder {folder_id}: {len(items)} files across {len(visited_folders)} folders")
    return items

def part_number(name):
    patterns = (
        r"^(.+?)\.part[._ -]?(\d{1,})$",
        r"^(.+?)[._ -](\d{3,})\.part$",
        r"^(.+?\.(?:nsp|nsz))[._-](\d{3,})$",
        r"^(.+?)[._-](\d{3,})$",
    )
    for pattern in patterns:
        m = re.fullmatch(pattern, name, re.I)
        if m:
            return m.group(1).strip(" ._-"), int(m.group(2))
    return None

# Estimate the complete Drive download before writing large files to the runner.
base_inventory = list_folder(BASE_FOLDER)
update_inventory = list_folder(UPDATE_FOLDER)
def relevant_size(item, base=False):
    name = item["name"].lower()
    if name.endswith((".nsp", ".nsz", ".zip")):
        if base and any(w in name for w in ("update", "patch")):
            return 0
        return int(item.get("size") or 0)
    if base and any(w in name for w in ("update", "dlc", "patch")):
        return 0
    return int(item.get("size") or 0) if part_number(item["name"]) else 0
estimated_download = sum(relevant_size(x, base=True) for x in base_inventory) + sum(relevant_size(x) for x in update_inventory)
free_before_download = shutil.disk_usage(ROOT).free
required_before_download = max(int(estimated_download * 2.0) + 6 * GIB, 30 * GIB)
print(f"Estimated Drive inputs: {estimated_download / GIB:.2f} GiB; free before download: {free_before_download / GIB:.2f} GiB; required reserve: {required_before_download / GIB:.2f} GiB")
if free_before_download < required_before_download:
    raise SystemExit("Insufficient runner disk space before downloading base + update + DLC; need 2x staged input estimate plus a 6 GiB extraction reserve.")

def download_file(item, destination):
    expected = int(item.get("size") or 0)
    if expected <= 0:
        raise SystemExit(f"Drive did not report a valid size for {item['name']}")
    request = drive.files().get_media(fileId=item["id"], supportsAllDrives=True)
    with destination.open("wb") as out:
        dl = MediaIoBaseDownload(out, request, chunksize=16 * 1024 * 1024)
        done = False
        while not done:
            status, done = dl.next_chunk(num_retries=5)
            if status:
                print(f"{item['name']}: {int(status.progress() * 100)}%", flush=True)
    if destination.stat().st_size != expected:
        raise SystemExit(f"Size mismatch for {item['name']}")
    return expected

def stage_package_folder(folder_id, label, output_name, exclude_extras=False, expected_parts=None):
    items = list_folder(folder_id)
    packages = [x for x in items if x["name"].lower().endswith((".nsp", ".nsz")) and not (exclude_extras and any(w in x["name"].lower() for w in ("update", "dlc", "patch")))]
    groups = {}
    for item in items:
        name = item["name"].strip()
        low = name.lower()
        if low.endswith((".zip", ".nsp", ".nsz")):
            continue
        if exclude_extras and any(w in low for w in ("update", "dlc", "patch")):
            continue
        parsed = part_number(name)
        if parsed:
            key, number = parsed
            bucket = groups.setdefault(key, {})
            if number in bucket:
                previous = bucket[number]
                same_file = previous["id"] == item["id"]
                same_content = (
                    int(previous.get("size") or 0) == int(item.get("size") or 0)
                    and bool(previous.get("md5Checksum"))
                    and previous.get("md5Checksum") == item.get("md5Checksum")
                )
                if same_file or same_content:
                    print(f"Skipping duplicate Drive listing for {label} part {number}: {name}")
                    continue
                raise SystemExit(
                    f"Conflicting duplicate {label} split-part number {number}: "
                    f"{previous['name']} (id={previous['id']}, size={previous.get('size')}, "
                    f"md5={previous.get('md5Checksum')}) vs "
                    f"{name} (id={item['id']}, size={item.get('size')}, "
                    f"md5={item.get('md5Checksum')}); refusing to choose different file contents."
                )
            bucket[number] = item
    if len(packages) == 1 and not groups:
        selected = [packages[0]]
        suffix = Path(packages[0]["name"]).suffix.lower()
        target = ROOT / (output_name + suffix)
        download_file(selected[0], target)
    elif not packages and len(groups) == 1:
        group = next(iter(groups.values()))
        nums = sorted(group)
        first = nums[0] if nums else 1
        if first not in (0, 1) or nums != list(range(first, first + len(nums))):
            raise SystemExit(f"{label} parts are not consecutive from 0 or 1: {nums}")
        if expected_parts is not None and len(nums) != expected_parts:
            raise SystemExit(f"{label} must contain exactly {expected_parts} split parts; found {len(nums)}")
        target = ROOT / (output_name + ".nsp")
        with target.open("wb") as out:
            for n in nums:
                item = group[n]
                temp = ROOT / (f".{label}-{n:05d}.part")
                download_file(item, temp)
                with temp.open("rb") as src:
                    shutil.copyfileobj(src, out, 8 * 1024 * 1024)
                temp.unlink()
        suffix = ".nsp"
    else:
        raise SystemExit(
            f"Expected exactly one {label} package or numbered part group; "
            f"packages={[x['name'] for x in packages]}, "
            f"groups={{k: sorted(v) for k,v in groups.items()}}"
        )
    with target.open("rb") as f:
        magic = f.read(4)
    if magic not in (b"PFS0", b"NSZ0"):
        raise SystemExit(f"{label} package has an invalid NSP/NSZ header: {magic!r}")
    if magic == b"NSZ0" and target.suffix.lower() != ".nsz":
        target = target.with_suffix(".nsz")
        target.with_suffix(".nsp").replace(target)
    print(f"Verified {label}: {target.name}, {target.stat().st_size / GIB:.2f} GiB")
    return target

base = stage_package_folder(BASE_FOLDER, "base", "Naruto-base", exclude_extras=True)
update = stage_package_folder(UPDATE_FOLDER, "update", "Naruto-update", expected_parts=100)
# DLC is supplied as a ZIP in the original game folder. Download and safely extract it.
base_items = list_folder(BASE_FOLDER)
zips = [x for x in base_items if x["name"].lower().endswith(".zip") and "dlc" in x["name"].lower()]
if not zips:
    # Accept a uniquely named ZIP even if its filename does not contain "DLC".
    zips = [x for x in base_items if x["name"].lower().endswith(".zip")]
if len(zips) != 1:
    raise SystemExit(f"Expected exactly one DLC ZIP in the original game folder; found {[x['name'] for x in zips]}")
zip_path = ROOT / "Naruto-DLC-source.zip"
download_file(zips[0], zip_path)
dlc_root = ROOT / "dlc-extracted"
dlc_root.mkdir(exist_ok=True)
with zipfile.ZipFile(zip_path) as archive:
    expanded_bytes = sum(info.file_size for info in archive.infolist() if not info.is_dir())
    free_for_extract = shutil.disk_usage(ROOT).free
    if free_for_extract < expanded_bytes + 2 * GIB:
        raise SystemExit(f"Insufficient free space to extract DLC ZIP: need {expanded_bytes / GIB:.2f} GiB plus 2 GiB reserve; have {free_for_extract / GIB:.2f} GiB")
    for info in archive.infolist():
        if info.is_dir():
            continue
        rel = PurePosixPath(info.filename)
        if rel.is_absolute() or ".." in rel.parts:
            raise SystemExit(f"Unsafe path in DLC ZIP: {info.filename}")
        dest = dlc_root.joinpath(*rel.parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out, 8 * 1024 * 1024)
zip_path.unlink()
dlc_packages = sorted(p for p in dlc_root.rglob("*") if p.is_file() and p.suffix.lower() in (".nsp", ".nsz"))
if not dlc_packages:
    raise SystemExit("The DLC ZIP did not contain any .nsp or .nsz packages.")
for index, source in enumerate(dlc_packages, 1):
    target = ROOT / f"Naruto-DLC-{index:02d}{source.suffix.lower()}"
    if target.exists():
        raise SystemExit(f"Duplicate DLC output name: {target.name}")
    shutil.move(str(source), target)
    with target.open("rb") as f:
        if f.read(4) not in (b"PFS0", b"NSZ0"):
            raise SystemExit(f"Invalid DLC package header: {target.name}")
    print(f"Verified DLC: {target.name}, {target.stat().st_size / GIB:.2f} GiB")
shutil.rmtree(dlc_root)
# Disk preflight uses the complete staged package size; build_ipa_from_nsp.py
# performs additional stage-by-stage checkpoints before extraction and IPA packaging.
packages = [p for p in ROOT.iterdir() if p.is_file() and p.suffix.lower() in (".nsp", ".nsz")]
total = sum(p.stat().st_size for p in packages)
free = shutil.disk_usage(ROOT).free
required = 10 * GIB  # package files are already staged; build_ipa_from_nsp.py enforces 6 GiB extraction/shader and 5 GiB IPA checkpoints
print(f"All packages: {total / GIB:.2f} GiB; free: {free / GIB:.2f} GiB; conservative reserve: {required / GIB:.2f} GiB")
if free < required:
    raise SystemExit("Insufficient runner disk space for base + update + DLC extraction, shaders, RomFS and IPA.")
print("Naruto base, update and DLC inputs are staged and verified.")
