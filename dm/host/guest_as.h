// Guest address-space block sizing (hle_svc.c mem_init_once), split out so the iOS cap is unit-tested (tests/t_guest_as.c).
// The block is 256 MB in front (modules) + heap region + stack region + alias region. A profile may carry a Mac
// bring-up layout (a 64 GB alias region, profile_guess.py's Unreal rule); on iOS a single reservation over about
// 6 GiB fails without the extended-virtual-addressing / increased-memory entitlement, which a sideloaded unsigned
// IPA cannot rely on, and 5 GiB is the total proven on a phone beside Metal. The host first tries the profile's
// layout as it stands (an entitled device keeps a large alias region, and mem_init_once probe-expands a small
// one); only when that reservation fails on iOS is the alias region capped to what fits the proven block -- never
// the stack or the heap, which keep their sizes -- and the game's own oversized address regions are made to fit
// inside it by the StandardAllocator / engine-region / region_cap gates, as in every other
// virtual-address-memory profile.
#pragma once
#include <stddef.h>
#include <stdint.h>

#define DM_GUEST_AS_FRONT 0x10000000ull   // 256 MB before the heap region; also the least alias region worth reserving
#define DM_IOS_GUEST_AS_MAX 0x140000000ull // 5 GiB: proven on a phone; 6 GiB reserves, 7 GiB fails (no entitlement)

// The block size to reserve; *alias_out is the alias region inside it, *capped_out whether iOS capped it.
// reserve is the whole block with alias_profile in it (front + heap + stack + alias_profile); alias_env, when
// set, replaces alias_profile (DM_ALIAS_SIZE). Returns 0 when even the front, heap and stack leave no room for
// a usable alias region in the iOS block (a profile error, not an mmap).
static inline uint64_t dm_guest_as_size(uint64_t reserve, uint64_t alias_profile, uint64_t alias_env,
                                        uint64_t stack, int ios, uint64_t *alias_out, int *capped_out) {
    if (reserve < alias_profile || reserve - alias_profile < stack) return 0;
    uint64_t fixed = reserve - alias_profile - stack;   // front + heap, kept as the profile has them
    uint64_t alias = alias_env ? alias_env : alias_profile;
    uint64_t total = fixed + stack + alias;
    *capped_out = 0;
    if (ios && total > DM_IOS_GUEST_AS_MAX) {
        if (fixed + stack > DM_IOS_GUEST_AS_MAX - DM_GUEST_AS_FRONT) return 0;
        alias = DM_IOS_GUEST_AS_MAX - fixed - stack;
        total = DM_IOS_GUEST_AS_MAX;
        *capped_out = 1;
    }
    *alias_out = alias;
    return total;
}
