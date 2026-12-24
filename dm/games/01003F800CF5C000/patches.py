from nso_asm import ADRP, BL, LDRX


def enable_scaleform_input(ctx):
    if None in ctx.others.values():
        return  # The matcher reports the missing function; do not enable native FPS.

    movie_advance = ctx.base + 0x20c
    pad_slot = ctx.address(ctx.others['pad state'])
    ctx.site(movie_advance, '000140f9')   # ldr x0, [x8]

    # At 60 fps a 30 fps Scaleform timeline can skip the poll for a one-tick
    # pad event. Give the movie at least one full timeline tick on input;
    # idle updates continue to use the elapsed time supplied by the game.
    advance = ctx.here()
    ctx.emit(ADRP(10, ctx.here(), pad_slot))
    ctx.emit(LDRX(10, 10, (pad_slot & 0xfff) // 8))
    ctx.emit(LDRX(10, 10))
    ctx.emit(0xb400022a)  # cbz x10, load_movie
    ctx.emit(LDRX(9, 10, 0x60 // 8))  # player 1 press and release
    ctx.emit(0xb940714b)  # ldr w11, [x10, #0x70] (repeat)
    ctx.emit(0xaa0b0129)  # orr x9, x9, x11
    for pad in (0xb0, 0x160):
        ctx.emit(LDRX(11, 10, (pad + 0x60) // 8))
        ctx.emit(0xaa0b0129)  # orr x9, x9, x11
        ctx.emit(0xb940014b | ((pad + 0x70) // 4) << 10)  # ldr w11, [x10, #repeat]
        ctx.emit(0xaa0b0129)  # orr x9, x9, x11
    ctx.emit(0xb40000a9)  # cbz x9, load_movie
    ctx.emit(0x52911129)  # mov w9, #0x8889
    ctx.emit(0x72a7a109)  # movk w9, #0x3d08, lsl #16 (1/30 s as a float)
    ctx.emit(0x1e270121)  # fmov s1, w9
    ctx.emit(0x1e216800)  # fmaxnm s0, s0, s1
    ctx.emit(LDRX(0, 8))  # load_movie: original ldr x0, [x8]
    ctx.emit(0xd65f03c0)  # ret

    ctx.put(movie_advance, [BL(movie_advance, advance)], 'Advance Scaleform a full tick on a pad event')
    # This rule is fps_required: only publish native 60 fps when the timing
    # functions and pad-state function all match and the input stub is installed.
    ctx.fps_ready = True


main_rate = 'Storm 4 display wait follows DM_FPS_TARGET'
main_input = 'Storm 4 Scaleform input at 60 fps'

# These two position-independent cuts are one all-or-nothing patch. At
# DM_FPS_TARGET=60 the one-vblank replacements run; at 30 or 0 the original
# UDIV instructions run, preserving the game's 30 fps content-rate units.
MATCH_CUTS = {'main': [
    {'name': main_rate, 'fps_60': True, 'functions': [
        {'size': 0x2b4,
         'fingerprints': ['fdc9e28f7c7ab2f6e5ebc14db0a429e98b20ec08d629f0dea9b8bb16698dd5a6'],
         'cuts': [(0x118, '2809c81a', '28008052', 'Use one display blank only for the 60 fps target')]},
        {'size': 0x48,
         'fingerprints': ['2fef4323f1759fba58c8e9e0711f7cb0e296d460758eed8bd04768ee4eaa3e54'],
         'cuts': [(0x28, '2409c81a', '24008052', 'Use one rate-setter blank only for the 60 fps target')]},
    ]},
]}

# The input fix is required before the host may enable the native 60 fps
# target. The same four functions are matched together on the supported build.
MATCH_STUBS = {'main': [
    {'name': main_input, 'size': 0x2ac,
     'fingerprints': ['118922bab9296660dbed513211950f91f1b828b42701360e924b9470b527e49e'],
     'stub': enable_scaleform_input,
     'fps_required': True,
     'others': {
         'display initialization': {
             'size': 0x2b4,
             'fingerprints': ['fdc9e28f7c7ab2f6e5ebc14db0a429e98b20ec08d629f0dea9b8bb16698dd5a6'],
         },
         'rate setter': {
             'size': 0x48,
             'fingerprints': ['2fef4323f1759fba58c8e9e0711f7cb0e296d460758eed8bd04768ee4eaa3e54'],
         },
         'pad state': {
             'size': 0x178,
             'fingerprints': ['8c4d3a5c2ad8227a2c9b789c63eb83c5cd7079180d1181f8c80beb7edc1ad30b'],
         },
     }},
]}

BINDING = [
    {'what': main_rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'Both display-wait functions match the 1.0.0 and 1.1.0 fingerprints; USA 1.2.0 reports the same main build ID as 1.1.0',
     'why': 'The 60 fps mode changes only the two display-wait instructions. DM_FPS_TARGET=30 or 0 runs the original instructions, leaving the game content rate and its 30 fps duration units unchanged.'},
    {'what': main_input, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'The main, display initialization, rate setter and pad-state functions matched in the USA 1.2.0 rewrite diagnostics',
     'why': 'The 30 fps Scaleform timeline can miss a one-tick pad event at 60 fps; the stub guarantees an input tick and gates native 60 fps on the complete match.'},
]
