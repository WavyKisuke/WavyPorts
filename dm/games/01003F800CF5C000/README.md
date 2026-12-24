# NARUTO SHIPPUDEN: ULTIMATE NINJA STORM 4 ROAD TO BORUTO (`01003F800CF5C000`)

The US prepared build currently used by the workflow is update 1.2.0 (`v131072`). Its `main` build ID begins `d3016fc0c0402dfb`, matching the supplied Storm 4 IPS32 patch. The patch is stored at [`exefs_patches/`](exefs_patches/) and is applied to the raw NSO before nxnative's relayout and iOS rewrite.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GiB reservation, 2.375 GiB alias region, 32 MiB system resource | [`game.tsv`](game.tsv) | The NPDM enables virtual address memory. A Mac boot measured a 2.03 GiB heap request. The configured heap region is 2.125 GiB. |
| NVN and GLSL libraries | [`gl_capture.tsv`](gl_capture.tsv) | The standard splitter finds 463 NVN stages, including 25 compute shaders. The game's OpenGL renderer compiles 387 GLSL stages at startup. |
| Modules `main`, `subsdk0`, `sdk` | [`game.tsv`](game.tsv) | `subsdk0` is NintendoSDK_movie. The host answers the GL imports. |

## Found on this game

- [An NVN sync fenced again exports a null GL fence](../../../docs/reference/rendering.md#an-nvn-sync-fenced-again-exports-a-null-gl-fence). The fix restores the title logo and button prompt.
- [A generated profile omits the OpenGL library from the app](../../../docs/reference/packing.md#a-generated-profile-omits-the-opengl-library-from-the-app). Both bundles need the OpenGL library for the game's UI.
- [A shorter mip chain lost the uploaded levels](../../../docs/reference/rendering.md#a-shorter-mip-chain-lost-the-uploaded-levels). The character colour maps are BGR565, which the view of the longer texture did not cover; characters drew black in battles and cutscenes.

## Frame rate and IPS32 patch

The supplied IPS32 patch is build-ID-specific. The workflow validates the original `ExeFS/main` build ID, the patch SHA-256, all 236 records, the 996-byte payload, and that every write fits the module image. It then passes the patch folder to `build_ipa_from_nsp.py --exefs-patches`, which bakes matching IPS32 records into the raw NSO before module relayout and rewriting. The rewrite log must confirm one patch file and 996 written bytes; a build that skips the patch fails verification.

The generic Storm 4 one-vblank display and rate-setter cuts are disabled. The workflow writes `DM_FPS_TARGET=30` and rejects an IPA containing those generic timing cuts. The IPS32 patch supplies the requested game-specific timing changes; the separate Scaleform input fix remains enabled so short pad events are not missed by the UI timeline.

**Version note:** the currently prepared Ports release is update 1.2.0 (`v131072`), not a verified 1.3.0 package. Its main build ID matches the IPS32 patch prefix, but this workflow does not relabel the package as 1.3.0. A genuine 1.3.0 package must be staged before claiming that version.

## Mac gameplay

The packaged Mac app reached active offline combat on an Apple M4 Pro with macOS 27.2.1 at 1600 × 900. The match showed both Naruto fighters, their Sasuke and Sakura support portraits, and the village arena. The app exited cleanly. From Game Mode Select, open **Free Battle**, choose an offline versus match against the CPU, then pick both teams and a stage. On the Mac keyboard, J confirms and K goes back. The game presents its license on first launch before opening the mode menu.

The 500-frame window around the battle capture had a median frame time of 41.78 ms (23.9 fps). A later 300-frame window in the same run had a median of 33.28 ms (30.0 fps). The title ran at about 24 fps before and after the fence fix.

The Mac app and unsigned IPA for 1.1.0 both contain the NVN and OpenGL libraries and the full RomFS. Other modes and physical iOS devices remain untested.

Startup logs a rejected GL sync deletion, a skipped NVN upload at mip level 6 on a texture with six levels, and a missing pipeline prewarm list. The pictured battle rendered with these warnings present.
