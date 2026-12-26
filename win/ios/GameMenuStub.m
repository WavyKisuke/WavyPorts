// Windows/Linux build has no Swift toolchain: GameMenu.swift's dm_game_menu, as an empty menu (settings stay on the launcher screen),
// and PrewarmUpload.swift's dm_prewarm_upload_schedule as a no-op (no prewarm upload from a Windows/Linux build).
#import <UIKit/UIKit.h>
void *dm_game_menu(void) { return (__bridge_retained void *)[UIMenu menuWithTitle:@"" children:@[]]; }
void dm_prewarm_upload_schedule(void) {}
