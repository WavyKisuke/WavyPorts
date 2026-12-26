# Guilty Gear Strive (`0100AB401F136000`)

Base package v524288, display version 1.08, SDK 14.3.0. ARC SYSTEM WORKS' Unreal Engine 4 game (project RED) on NVN. Modules `main`, `subsdk0` and `sdk` are registered in [`game.tsv`](game.tsv); the extracted archive also holds `subsdk1`–`subsdk4`, which the profile does not load. Epic Online Services ships as an NRO the game loads through `nn::ro` (`nro/EOSSDK-Switch-Shipping.nro`; `main` imports 211 `EOS_*` symbols from it), so the NRO collection must find it in the RomFS; it is collected and loaded like any other registered NRO, and the host's offline network/SSL/account boundary keeps it offline (the `nnssl*` C interface zeroes its output parameters on the offline failure path, `dm/host/hle_ssl.c`).

**Status: open.** The profile is based on hidayat077/Polar's survey of the same USA title ID and package version. It has not reached a first frame on an iPhone: the boot black-screens inside `main`'s DT_INIT (783 init_array entries). No shader tables are committed; a build's split writes its own tables into the working profile. The failure history below is from the universal Windows + Linux workflow runs and device boots of 2026-12-24/25 (iPhone 12 Pro Max, LiveContainer, Increased Memory Limit off); each step moved the failure, none is a fix claim until a device log shows `nnMain` or a first frame.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | The registered builds of v524288 (1.08); other modules in the archive are not loaded |
| `romfs_marker RED/Content/Paks/pakchunk0-Switch.pak` | `game.tsv` | The one version-9 pak that holds the game (408,330 entries); also the staging check for an extracted archive |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x5000000` | `game.tsv` | The proven 5 GB iOS block, replacing the imported Mac bring-up layout (64 GB alias) that iOS cannot reserve without the extended-virtual-addressing entitlement (`FATAL reserve guest AS 64.62 GiB, errno 12`). An oversized profile whose reservation fails on iOS is also retried capped to this block (`dm/host/guest_as.h`) |
| `region_cap 1` | `game.tsv` | No `-SwitchVirtualAddressSpaceSize=` game_args: this `nninitStartup` reserves the engine region only when the argument is absent (the Pikmin 4 trap), so capping by argument left the region base 0 and a static constructor parked in a condvar wait (run #23, `init_array[13]`, svc 0x1C, lock `sdk+0xdb807c`). The rewriter's generic engine-region gate (`dm/tools/ue_region.py`) caps the 62 GB request and the stored size together where its chain holds; `region_cap` is the fallback at the SDK gate (`hle_svc.c` `region_ask`), which also tells the engine the capped size (the qword beside the region out pointer, equality-checked against the original ask) |
| `ue_malloc_cut 1` | `game.tsv` | FMallocBinned3 host-allocator cut found by the rewriter (`dm/tools/ue_malloc.py`, the generic finder every Unreal main gets); opting in makes a broken Binned3 chain fail the rewrite, and a rewrite without `UE_MALLOC_VT`/`UE_MALLOC_SLOT` a red line in the host (`hle_uemalloc.c`). Run #24's allocator recursion is the evidence |
| `pad_layout full` | `game.tsv` | From the imported profile |

## Files and shaders

- One Unreal Engine 4 pak, `RED/Content/Paks/pakchunk0-Switch.pak` (version 9, AES-encrypted index; the key is the one Unreal embeds in `main`, found in memory only and never logged). Entries are zstd/Zlib/stored, decoded in-process whatever case the footer spells the method in. The shaders are inline in its cooked `.uexp` packages and in `Engine/GlobalShaderCache-GLSL_SWITCH.bin`; `shader_groups` names the global cache, `Engine/` and `RED/` groups. The split finds 60,378 shaders.
- No committed `shader_map.tsv` / `shader_facts.tsv` / `shader_pairs.tsv`: the first build's split writes them into the working profile.

## Found on this game

- Pak version 9 (and 8) support, the encrypted-index key search (including clang's split 16-byte key literals), and case-insensitive compression dispatch were all found on this game's pak; the split then read all 408,330 entries with no decoder host.
- The DT_INIT hang's shape, settled by the SVC history (run #23): svc 0x1C with lock `sdk+0xdb807c`, tag = lock pre-word = `0x1001`, timeout -1, constructor `init_array[13]` (`main+0x80ad50`), all 48 earlier SVCs returning 0 and no `CreateThread` ever attempted — a legit infinite predicate wait whose signaller was never set up, not broken thread identity, an unheld lock, EOS stubs, or the unloaded `subsdk1`–`subsdk4`. Reverse-order module DT_INIT (dependencies first) hung identically (run #22), so init order was not the cause either.
- Run #24, with `region_cap` alone: the 62 GB request was shrunk to 4.06 GB and the condvar wait went away, but the engine still believed its region was 62 GB, FMallocBinned3 committed past the real end, and its `AllocateMemoryPage` failure path recursed (~27k suppressed `OutputDebugString` lines) into a stack overflow. The host now tells the engine the true size at `region_got`, the first 16 guest debug lines are always logged, the crash handler reads stack words with `vm_read_overwrite`, and a SIGALRM that finds a crash dump already owned exits whoever receives it instead of parking a non-owner thread.
- Diagnostics added for this hang, for every game: the DT_INIT watchdog (`DM_DT_INIT_WATCH`, thread dump plus init_array offsets on a stall, `loader.c` `dm_run_dt_init`, also used for NRO `LoadModule` init), backtrace frames named by their nearest defined symbol (`dm_module_nearest_sym`), and the SVC history ring printed by the thread dump (`hle_svc.c`).

## Open

- A device boot past `main` DT_INIT to `nnMain` / first frame, with the engine-region gate or `region_cap` telling the true size and the FMallocBinned3 cut installed. Which of those the boot actually used is in the log (`Unreal's engine region`, `region_cap`, `engine region size told`, the allocator gate line); if it still waits, the DT_INIT watchdog dump, the symbolicated backtrace and the SVC history name where.
- Whether the generic engine-region chain (`ue_region.py`) and the Binned3 chain (`ue_malloc.py`) hold on this build's `main` (`2167621035d65f3ef051134f64a9fec5`): the rewrite log says so, or fails the build for the opted-in cut.
- Shader tables, a Mac gameplay test, and everything past the first frame (EOS offline behaviour included) are unverified.
