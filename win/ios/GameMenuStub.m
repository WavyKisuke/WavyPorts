// Windows/Linux build has no Swift toolchain: GameMenu.swift's dm_game_menu, as an empty menu (settings stay on the launcher screen).
#import <UIKit/UIKit.h>
void *dm_game_menu(void) { return (__bridge_retained void *)[UIMenu menuWithTitle:@"" children:@[]]; }
