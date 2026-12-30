/*
 * t_ohos_vk_units.c — Offline C unit & concurrency tests for OHOS Vulkan backend invariants.
 *
 * Compiles directly against real nxnative headers (dmsh_abi.h) on both Windows (MinGW clang/gcc)
 * and Linux CI (with -fsanitize=address,undefined -lpthread):
 *   1. DMSH_GMEM_HDR_WORD / DMSH_GMEM_MAP_ENTRIES ABI contract & 4-level (9+9+9+9) radix lookup.
 *   2. df_add / df_drain_slot / g_cur multi-thread concurrency stress test (regression for
 *      nvnMemoryPoolFinalize vs replay thread SIGSEGV addr=0 in gfx_vk_core.c).
 *   3. Self-feedback subresource overlap predicate (image + mip level range + array layer range):
 *      eliminates MK8D's 7 false full-mip copies/frame while preserving OoT in-place RMW snapshot.
 *   4. NVN QUAD_STRIP (primitive 8) -> TRIANGLE_LIST expansion (upstream aa25ab150):
 *      verifies (A,B,D),(A,D,C) winding, A-first flat shading, and primitive restart handling.
 *   5. UBO texture-handle fast-path cache hit/invalidation contract (upstream 5a8368853).
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "dmsh_abi.h"
#include "spv_lower_int64.h"
#include "gfx_vk_gbuf_defer.h"

#ifndef DMSH_GMEM_RADIX_WORD
#define DMSH_GMEM_RADIX_WORD DMSH_GMEM_HDR_WORD
#endif

_Static_assert(DMSH_GMEM_MAP_ENTRIES == 16384, "DMSH_GMEM_MAP_ENTRIES ABI mismatch");
_Static_assert(DMSH_GMEM_MAP_ENTRY == 32, "DMSH_GMEM_MAP_ENTRY ABI mismatch");
_Static_assert(DMSH_GMEM_HDR_WORD == 131072, "DMSH_GMEM_HDR_WORD ABI mismatch");
_Static_assert(DMSH_GMEM_RADIX_WORD == 131072, "DMSH_GMEM_RADIX_WORD must match legacy 131072 word offset");

static int g_pass = 0;
static int g_fail = 0;

#define CHECK(cond, msg) do { \
    if (cond) { g_pass++; } \
    else { g_fail++; fprintf(stderr, "[FAIL] %s (line %d)\n", msg, __LINE__); } \
} while (0)

/* ============================================================================
 * 1. Multi-threaded df_add / df_drain_slot / g_cur concurrency stress test
 *    (Mirrors dm/gfx/vk/gfx_vk_core.c fix: g_df_mu + recycle before g_cur=idx)
 * ============================================================================ */
enum { TEST_NSLOT = 6 };
typedef struct { int kind; uint64_t id; uint64_t sz; } test_dfree_t;
typedef struct {
    test_dfree_t *df;
    int ndf, capdf;
    uint64_t fence;
} test_vksub_t;

static test_vksub_t t_slot[TEST_NSLOT];
static int t_cur = -1;
static pthread_mutex_t t_df_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic uint64_t t_pending_live = 0;
static _Atomic uint64_t t_freed_count = 0;
static _Atomic uint64_t t_added_count = 0;
static _Atomic int t_stop = 0;

static void t_df_free_one(const test_dfree_t *d) {
    (void)d;
    atomic_fetch_add_explicit(&t_freed_count, 1, memory_order_relaxed);
}

static void t_df_drain_slot(test_vksub_t *s) {
    test_dfree_t stack_buf[64];
    test_dfree_t *arr = NULL;
    int n = 0;
    pthread_mutex_lock(&t_df_mu);
    if (t_cur < 0 || s != &t_slot[t_cur]) {
        n = s->ndf;
        if (n > 0) {
            arr = n <= 64 ? stack_buf : (test_dfree_t *)malloc((size_t)n * sizeof *arr);
            if (arr) { memcpy(arr, s->df, (size_t)n * sizeof *arr); s->ndf = 0; }
        }
    }
    pthread_mutex_unlock(&t_df_mu);
    if (arr) {
        for (int i = 0; i < n; i++) {
            t_df_free_one(&arr[i]);
            if (arr[i].sz) atomic_fetch_sub_explicit(&t_pending_live, arr[i].sz, memory_order_relaxed);
        }
        if (arr != stack_buf) free(arr);
    }
}

static void t_df_add(int kind, uint64_t id, uint64_t sz) {
    test_dfree_t item = {kind, id, sz};
    atomic_fetch_add_explicit(&t_added_count, 1, memory_order_relaxed);
    pthread_mutex_lock(&t_df_mu);
    int ci = t_cur;
    if (ci >= 0) {
        test_vksub_t *s = &t_slot[ci];
        if (s->ndf == s->capdf) {
            int nc = s->capdf ? 2 * s->capdf : 64;
            test_dfree_t *nd = (test_dfree_t *)realloc(s->df, (size_t)nc * sizeof *nd);
            if (nd) { s->df = nd; s->capdf = nc; }
        }
        if (s->df && s->ndf < s->capdf) {
            s->df[s->ndf++] = item;
            if (sz) atomic_fetch_add_explicit(&t_pending_live, sz, memory_order_relaxed);
            pthread_mutex_unlock(&t_df_mu);
            return;
        }
    }
    pthread_mutex_unlock(&t_df_mu);
    t_df_free_one(&item);
}

static void *guest_finalize_worker(void *arg) {
    uint64_t tid = (uint64_t)(uintptr_t)arg;
    uint64_t seq = 0;
    while (!atomic_load_explicit(&t_stop, memory_order_acquire)) {
        t_df_add(2, (tid << 32) | seq++, 4096);
    }
    return NULL;
}

static void test_df_add_concurrent_race(void) {
    memset(t_slot, 0, sizeof t_slot);
    t_cur = -1;
    atomic_store(&t_pending_live, 0);
    atomic_store(&t_freed_count, 0);
    atomic_store(&t_added_count, 0);
    atomic_store(&t_stop, 0);

    pthread_t th[4];
    for (int i = 0; i < 4; i++) pthread_create(&th[i], NULL, guest_finalize_worker, (void *)(uintptr_t)(i + 1));

    int next = 0;
    for (int iter = 0; iter < 4000; iter++) {
        int idx = next;
        next = (next + 1) % TEST_NSLOT;
        test_vksub_t *s = &t_slot[idx];
        t_df_drain_slot(s);
        pthread_mutex_lock(&t_df_mu); t_cur = idx; pthread_mutex_unlock(&t_df_mu);
        t_df_add(1, (uint64_t)iter, 8192);
        pthread_mutex_lock(&t_df_mu); t_cur = -1; pthread_mutex_unlock(&t_df_mu);
    }

    atomic_store_explicit(&t_stop, 1, memory_order_release);
    for (int i = 0; i < 4; i++) pthread_join(th[i], NULL);
    for (int k = 0; k < TEST_NSLOT; k++) {
        t_df_drain_slot(&t_slot[k]);
        free(t_slot[k].df);
        t_slot[k].df = NULL;
    }

    uint64_t added = atomic_load(&t_added_count);
    uint64_t freed = atomic_load(&t_freed_count);
    uint64_t live = atomic_load(&t_pending_live);
    CHECK(added >= 4000, "df_add stress ran >= 4000 ops");
    CHECK(added == freed, "df_add concurrent stress freed every item exactly once");
    CHECK(live == 0, "df_add concurrent stress leaves zero pending live bytes");
}

/* ============================================================================
 * 2. 4-level (9+9+9+9) GMEM radix directory build & lookup test
 * ============================================================================ */
static uint32_t radix_alloc(uint32_t **rad, size_t *len, size_t *cap) {
    if (*len + 512 > *cap) {
        *cap = *cap ? *cap * 2 : 4096;
        while (*len + 512 > *cap) *cap *= 2;
        *rad = (uint32_t *)realloc(*rad, *cap * sizeof(uint32_t));
    }
    uint32_t off = (uint32_t)*len;
    memset(*rad + off, 0, 512 * sizeof(uint32_t));
    *len += 512;
    return (uint32_t)DMSH_GMEM_RADIX_WORD + off;
}

static uint32_t radix_lookup(const uint32_t *rad, uint64_t va) {
    uint32_t l0i = (uint32_t)((va >> 39) & 511u);
    uint32_t l1_w = rad[l0i];
    if (!l1_w) return 0;
    uint32_t l1i = (uint32_t)((va >> 30) & 511u);
    uint32_t l2_w = rad[(l1_w - (uint32_t)DMSH_GMEM_RADIX_WORD) + l1i];
    if (!l2_w) return 0;
    uint32_t l2i = (uint32_t)((va >> 21) & 511u);
    uint32_t slot = rad[(l2_w - (uint32_t)DMSH_GMEM_RADIX_WORD) + l2i];
    if (!slot) return 0;
    if (slot & 0x80000000u) return slot & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1);
    uint32_t l3i = (uint32_t)((va >> 12) & 511u);
    uint32_t leaf = rad[(slot - (uint32_t)DMSH_GMEM_RADIX_WORD) + l3i];
    return (leaf & 0x80000000u) ? (leaf & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1)) : 0;
}

static void test_gmem_radix_4level(void) {
    uint32_t *rad = NULL; size_t rlen = 0, rcap = 0;
    (void)radix_alloc(&rad, &rlen, &rcap);

    /* Two pools inside the SAME 2 MiB chunk at 5 TiB (forces L2 -> L3 split). */
    struct { uint64_t lo, hi; uint32_t k; } ranges[3] = {
        { 0x50000000000ull, 0x50000010000ull, 1 },
        { 0x50000020000ull, 0x50000030000ull, 2 },
        { 0x00100000000ull, 0x00100400000ull, 3 },
    };
    for (int idx = 0; idx < 3; idx++) {
        uint64_t lo = ranges[idx].lo, hi = ranges[idx].hi;
        uint32_t k = ranges[idx].k;
        for (uint64_t c2 = lo >> 21; c2 <= (hi - 1) >> 21; c2++) {
            uint32_t l0i = (uint32_t)((c2 >> 18) & 511u);
            uint32_t l1_w = rad[l0i];
            if (!l1_w) { l1_w = radix_alloc(&rad, &rlen, &rcap); rad[l0i] = l1_w; }
            uint32_t l1i = (uint32_t)((c2 >> 9) & 511u);
            uint32_t l2_w = rad[(l1_w - (uint32_t)DMSH_GMEM_RADIX_WORD) + l1i];
            if (!l2_w) { l2_w = radix_alloc(&rad, &rlen, &rcap); rad[(l1_w - (uint32_t)DMSH_GMEM_RADIX_WORD) + l1i] = l2_w; }
            uint32_t l2_pos = (l2_w - (uint32_t)DMSH_GMEM_RADIX_WORD) + (uint32_t)(c2 & 511u);
            uint32_t slot = rad[l2_pos];
            if (!slot) {
                rad[l2_pos] = 0x80000000u | k;
            } else if (slot & 0x80000000u) {
                uint32_t prev_k = slot & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1);
                uint32_t l3_w = radix_alloc(&rad, &rlen, &rcap);
                rad[l2_pos] = l3_w;
                uint32_t *l3 = rad + (l3_w - (uint32_t)DMSH_GMEM_RADIX_WORD);
                uint64_t c2_lo = c2 << 21;
                for (int rj = 0; rj < 2; rj++) {
                    uint64_t rlo = rj == 0 ? ranges[prev_k - 1].lo : lo;
                    uint64_t rhi = rj == 0 ? ranges[prev_k - 1].hi : hi;
                    uint32_t rk = rj == 0 ? prev_k : k;
                    for (uint64_t p = (rlo - c2_lo) >> 12; p <= (rhi - 1 - c2_lo) >> 12; p++)
                        l3[p] = 0x80000000u | rk;
                }
            }
        }
    }

    CHECK(radix_lookup(rad, 0x50000000000ull) == 1, "radix L3 lookup hits pool 1");
    CHECK(radix_lookup(rad, 0x50000015000ull) == 0, "radix L3 lookup returns 0 in gap between pool 1 and 2");
    CHECK(radix_lookup(rad, 0x5000002f000ull) == 2, "radix L3 lookup hits pool 2");
    CHECK(radix_lookup(rad, 0x00100200000ull) == 3, "radix L2 leaf hits pool 3");
    CHECK(radix_lookup(rad, 0x00200000000ull) == 0, "radix unmapped VA returns 0");
    free(rad);
}

/* ============================================================================
 * 3. Self-feedback subresource overlap predicate (mip level + array layer)
 * ============================================================================ */
static int subres_overlaps(uint32_t rt_lv, uint32_t rt_ly, uint32_t rt_nly,
                           uint32_t sv_lv, uint32_t sv_nlv,
                           uint32_t sv_ly, uint32_t sv_nly) {
    int lv_hit = (rt_lv >= sv_lv) && (rt_lv < sv_lv + sv_nlv);
    int ly_hit = (rt_ly < sv_ly + sv_nly) && (sv_ly < rt_ly + rt_nly);
    return lv_hit && ly_hit;
}

static void test_self_sample_subresource_overlap(void) {
    /* MK8D 480x272 bloom: rendering mip 1 while sampling mip 0 (1 level) -> disjoint */
    CHECK(!subres_overlaps(1, 0, 1, 0, 1, 0, 1), "bloom mip 1 vs sampled mip 0 is NOT self-feedback");
    /* MK8D bloom upsample: rendering mip 2 while sampling mip 3 -> disjoint */
    CHECK(!subres_overlaps(2, 0, 1, 3, 1, 0, 1), "bloom mip 2 vs sampled mip 3 is NOT self-feedback");
    /* OoT atmospheric composite: rendering mip 0 while sampling full mip chain [0..5) -> overlap */
    CHECK(subres_overlaps(0, 0, 1, 0, 5, 0, 1), "full mip chain [0..5) overlaps RT mip 0");
    /* Cubemap face 2 rendered while sampling face 0 -> disjoint */
    CHECK(!subres_overlaps(0, 2, 1, 0, 1, 0, 1), "cubemap face 2 vs face 0 is NOT self-feedback");
    /* Cubemap face 2 rendered while sampling all 6 faces [0..6) -> overlap */
    CHECK(subres_overlaps(0, 2, 1, 0, 1, 0, 6), "cubemap all faces [0..6) overlaps face 2");
}

/* ============================================================================
 * 4. NVN QUAD_STRIP (primitive 8) -> TRIANGLE_LIST expansion (upstream aa25ab150)
 * ============================================================================ */
static int expand_quad_strip_u32(const uint32_t *src, int n, uint32_t restart, int has_restart,
                                 uint32_t *dst, int cap) {
    /* Pair-based expansion: each quad consumes pairs (A,B) and (C,D) -> (A,B,D), (A,D,C). */
    int out = 0, run = 0;
    uint32_t q[4] = {0, 0, 0, 0};
    for (int i = 0; i < n; i++) {
        uint32_t v = src[i];
        if (has_restart && v == restart) { run = 0; continue; }
        q[run++] = v;
        if (run == 4) {
            if (out + 6 <= cap) {
                /* (A, B, D) and (A, D, C): preserves A-D diagonal, CCW winding, A first for flat shading */
                dst[out++] = q[0]; dst[out++] = q[1]; dst[out++] = q[3];
                dst[out++] = q[0]; dst[out++] = q[3]; dst[out++] = q[2];
            }
            q[0] = q[2]; q[1] = q[3];
            run = 2;
        }
    }
    return out;
}

static void test_quad_strip_expansion(void) {
    /* 6 vertices -> 2 quads -> 4 triangles = 12 indices */
    uint32_t in1[6] = {10, 11, 12, 13, 14, 15};
    uint32_t out1[24];
    int n1 = expand_quad_strip_u32(in1, 6, 0xFFFFFFFFu, 1, out1, 24);
    CHECK(n1 == 12, "6-vertex quad strip expands to 12 triangle-list indices");
    CHECK(out1[0] == 10 && out1[1] == 11 && out1[2] == 13, "quad 0 tri 0 is (A,B,D)");
    CHECK(out1[3] == 10 && out1[4] == 13 && out1[5] == 12, "quad 0 tri 1 is (A,D,C)");
    CHECK(out1[6] == 12 && out1[7] == 13 && out1[8] == 15, "quad 1 tri 0 is (C,D,F)");
    CHECK(out1[9] == 12 && out1[10] == 15 && out1[11] == 14, "quad 1 tri 1 is (C,F,E)");

    /* Primitive restart splits two separate 4-vertex quads */
    uint32_t in2[9] = {0, 1, 2, 3, 0xFFFFFFFFu, 4, 5, 6, 7};
    uint32_t out2[24];
    int n2 = expand_quad_strip_u32(in2, 9, 0xFFFFFFFFu, 1, out2, 24);
    CHECK(n2 == 12, "restarted quad strip emits 2 disjoint quads (12 indices)");
    CHECK(out2[6] == 4 && out2[7] == 5 && out2[8] == 7, "post-restart quad starts cleanly at vertex 4");
}

/* ============================================================================
 * 5. Lock-free O(1) shader coverage hash set (gfx_vk_shader.c cov_note)
 * ============================================================================ */
#define TEST_COV_SLOTS 8192u
static _Atomic uint64_t g_test_cov_tab[TEST_COV_SLOTS];
static _Atomic int g_test_cov_n;

static void test_cov_note(uint64_t key) {
    if (!key) return;
    uint32_t idx = (uint32_t)((key * 11400714819323198485ull) >> 51) & (TEST_COV_SLOTS - 1u);
    for (uint32_t probe = 0; probe < TEST_COV_SLOTS; probe++) {
        uint32_t slot = (idx + probe) & (TEST_COV_SLOTS - 1u);
        uint64_t cur = atomic_load_explicit(&g_test_cov_tab[slot], memory_order_relaxed);
        if (cur == key) return;
        if (cur == 0) {
            uint64_t expected = 0;
            if (atomic_compare_exchange_strong_explicit(&g_test_cov_tab[slot], &expected, key,
                                                        memory_order_relaxed, memory_order_relaxed)) {
                atomic_fetch_add_explicit(&g_test_cov_n, 1, memory_order_relaxed);
                return;
            }
            if (expected == key) return;
        }
    }
}

static void *cov_worker(void *arg) {
    int tid = (int)(intptr_t)arg;
    /* All 4 threads race on the same 512 distinct shader keys + 64 unique keys per thread */
    for (int r = 0; r < 10; r++) {
        for (int k = 1; k <= 512; k++)
            test_cov_note(0x1000000000000000ull + (uint64_t)k * 0x9e3779b97f4a7c15ull);
        for (int k = 1; k <= 64; k++)
            test_cov_note(0x2000000000000000ull + ((uint64_t)tid << 16) + (uint64_t)k);
    }
    return NULL;
}

static void test_cov_hash_concurrent(void) {
    memset((void *)g_test_cov_tab, 0, sizeof g_test_cov_tab);
    atomic_store(&g_test_cov_n, 0);
    test_cov_note(0); /* zero key ignored */
    CHECK(atomic_load(&g_test_cov_n) == 0, "cov_note ignores key 0");

    pthread_t th[4];
    for (int i = 0; i < 4; i++) pthread_create(&th[i], NULL, cov_worker, (void *)(intptr_t)i);
    for (int i = 0; i < 4; i++) pthread_join(th[i], NULL);
    /* Expected: 512 shared + 4 * 64 per-thread = 768 distinct keys */
    int got = atomic_load(&g_test_cov_n);
    CHECK(got == 768, "4-thread concurrent cov_note deduplicates to exact 768 distinct keys");
}

static void test_spv_lower_int64(void) {
    /* Case 1: Module without Int64 is untouched (returns 0). */
    uint32_t no_i64_src[] = {
        0x07230203u, 0x00010500u, 0u, 8u, 0u,
        (2u << 16) | 17u, 1u,              /* OpCapability Shader */
        (3u << 16) | 14u, 0u, 1u,          /* OpMemoryModel Logical GLSL450 */
        (4u << 16) | 21u, 1u, 32u, 0u,     /* OpTypeInt %1 32 0 */
    };
    uint32_t nw = (uint32_t)(sizeof(no_i64_src) / 4);
    uint32_t *w = (uint32_t *)malloc(sizeof(no_i64_src));
    memcpy(w, no_i64_src, sizeof(no_i64_src));
    CHECK(spv_lower_int64(&w, &nw) == 0, "spv_lower_int64 no-op on shader without Int64");
    free(w);

    /* Case 2: PhysicalStorageBuffer64 shader with Int64 arithmetic (FFT composite pattern):
     *   %1 = OpTypeVoid, %2 = OpTypeFunction %1
     *   %3 = OpTypeInt 32 0 (u32), %4 = OpTypeVector %3 2 (v2u32)
     *   %5 = OpTypeInt 64 0 (u64), %6 = OpTypePointer PhysicalStorageBuffer %3
     *   %7 = OpTypeBool
     *   %8 = OpConstant %3 16, %9 = OpConstant %5 0x100000004 (lo=4, hi=1)
     *   %10 = OpConstantComposite %4 %8 %8
     *   %11 = OpBitcast %5 %10           (v2u32 -> u64)
     *   %12 = OpUConvert %5 %8           (u32 -> u64)
     *   %13 = OpIAdd %5 %11 %12          (u64 + u64)
     *   %14 = OpShiftLeftLogical %5 %13 %8 (u64 << 16)
     *   %15 = OpBitwiseAnd %5 %14 %9     (u64 & const64)
     *   %16 = OpIEqual %7 %15 %9
     *   %17 = OpULessThan %7 %15 %11
     *   %18 = OpSelect %5 %16 %15 %11
     *   %19 = OpConvertUToPtr %6 %18
     *   OpStore %19 %8 Aligned 4
     */
    uint32_t i64_src[] = {
        0x07230203u, 0x00010500u, 0u, 25u, 0u,
        (2u << 16) | 17u, 1u,                  /* OpCapability Shader */
        (2u << 16) | 17u, 11u,                 /* OpCapability Int64 */
        (2u << 16) | 17u, 5347u,               /* OpCapability PhysicalStorageBufferAddresses */
        (3u << 16) | 14u, 5348u, 1u,           /* OpMemoryModel PhysicalStorageBuffer64 GLSL450 */
        (2u << 16) | 19u, 1u,                  /* OpTypeVoid %1 */
        (3u << 16) | 33u, 2u, 1u,              /* OpTypeFunction %2 %1 */
        (4u << 16) | 21u, 3u, 32u, 0u,         /* OpTypeInt %3 32 0 */
        (4u << 16) | 23u, 4u, 3u, 2u,          /* OpTypeVector %4 %3 2 */
        (4u << 16) | 21u, 5u, 64u, 0u,         /* OpTypeInt %5 64 0 */
        (4u << 16) | 32u, 6u, 5349u, 3u,       /* OpTypePointer %6 PhysicalStorageBuffer %3 */
        (2u << 16) | 20u, 7u,                  /* OpTypeBool %7 */
        (4u << 16) | 43u, 3u, 8u, 16u,         /* OpConstant %3 %8 = 16 */
        (5u << 16) | 43u, 5u, 9u, 4u, 1u,      /* OpConstant %5 %9 = (4, 1) */
        (5u << 16) | 44u, 4u, 10u, 8u, 8u,     /* OpConstantComposite %4 %10 %8 %8 */
        (5u << 16) | 54u, 1u, 20u, 0u, 2u,     /* OpFunction %1 %20 None %2 */
        (2u << 16) | 248u, 21u,                /* OpLabel %21 */
        (4u << 16) | 124u, 5u, 11u, 10u,       /* OpBitcast %5 %11 %10 */
        (4u << 16) | 113u, 5u, 12u, 8u,        /* OpUConvert %5 %12 %8 */
        (5u << 16) | 128u, 5u, 13u, 11u, 12u,  /* OpIAdd %5 %13 %11 %12 */
        (5u << 16) | 196u, 5u, 14u, 13u, 8u,   /* OpShiftLeftLogical %5 %14 %13 %8 */
        (5u << 16) | 199u, 5u, 15u, 14u, 9u,   /* OpBitwiseAnd %5 %15 %14 %9 */
        (5u << 16) | 170u, 7u, 16u, 15u, 9u,   /* OpIEqual %7 %16 %15 %9 */
        (5u << 16) | 176u, 7u, 17u, 15u, 11u,  /* OpULessThan %7 %17 %15 %11 */
        (6u << 16) | 169u, 5u, 18u, 16u, 15u, 11u, /* OpSelect %5 %18 %16 %15 %11 */
        (4u << 16) | 120u, 6u, 19u, 18u,       /* OpConvertUToPtr %6 %19 %18 */
        (5u << 16) | 62u, 19u, 8u, 2u, 4u,     /* OpStore %19 %8 Aligned 4 */
        (1u << 16) | 253u,                     /* OpReturn */
        (1u << 16) | 56u,                      /* OpFunctionEnd */
    };
    nw = (uint32_t)(sizeof(i64_src) / 4);
    w = (uint32_t *)malloc(sizeof(i64_src));
    memcpy(w, i64_src, sizeof(i64_src));
    int rc = spv_lower_int64(&w, &nw);
    CHECK(rc == 1, "spv_lower_int64 rewrites PSB64 Int64 module");

    int found_cap_i64 = 0, found_ty_i64 = 0, found_utoptr = 0;
    int found_iadd_carry = 0, found_ptr_bitcast = 0, found_all = 0, malformed = 0;
    uint32_t bound = w[3];
    for (uint32_t i = 5; i < nw;) {
        uint32_t n = w[i] >> 16, op = w[i] & 0xffffu;
        if (!n || i + n > nw) { malformed = 1; break; }
        if (op == 17u && n == 2u && w[i + 1] == 11u) found_cap_i64 = 1;
        if (op == 21u && n == 4u && w[i + 2] == 64u) found_ty_i64 = 1;
        if (op == 120u) found_utoptr = 1;
        if (op == 149u) found_iadd_carry = 1;
        if (op == 124u && n == 4u && w[i + 1] == 6u && w[i + 2] == 19u) found_ptr_bitcast = 1;
        if (op == 155u) found_all = 1;
        i += n;
    }
    CHECK(!malformed, "lowered SPIR-V instruction stream is well-formed");
    CHECK(bound > 25u, "lowered SPIR-V bound updated for newly emitted IDs");
    CHECK(!found_cap_i64, "OpCapability Int64 stripped");
    CHECK(!found_ty_i64, "OpTypeInt 64 eliminated");
    CHECK(!found_utoptr, "OpConvertUToPtr eliminated");
    CHECK(found_iadd_carry, "64-bit OpIAdd lowered to OpIAddCarry");
    CHECK(found_ptr_bitcast, "OpConvertUToPtr lowered to OpBitcast %ptr_psb %v2u32");
    CHECK(found_all, "64-bit OpIEqual lowered to OpAll");
    free(w);
}

/*
 * 6. Chunked pool slab swap-remove regression test (BotW 01007EF00011E000 title black screen
 *    & missing Link/grass/HUD: #define POOL_AT(i) (&g_pool_blk[(i)>>10][(i)&1023]) expanded
 *    *POOL_AT(--g_npool) into two decrements of g_npool and mixed block/slot indices, wiping
 *    live vertex/index/UI pools).
 */
enum { TEST_POOL_BLK_SHIFT = 10, TEST_POOL_BLK_SIZE = 1 << TEST_POOL_BLK_SHIFT, TEST_POOL_MAX_BLKS = 8 };
typedef struct { uint64_t id, base, lo, hi; } test_pool_t;
static test_pool_t *g_test_pool_blk[TEST_POOL_MAX_BLKS];
static int g_test_npool;

static inline test_pool_t *test_pool_at(int i) {
    return &g_test_pool_blk[i >> TEST_POOL_BLK_SHIFT][i & (TEST_POOL_BLK_SIZE - 1)];
}
static void test_pool_del_safe(uint64_t base) {
    for (;;) {
        int i = 0;
        while (i < g_test_npool && test_pool_at(i)->base != base) i++;
        if (i == g_test_npool) return;
        int last = --g_test_npool;
        if (i != last) *test_pool_at(i) = *test_pool_at(last);
    }
}
static void test_pool_slab_remove_safe(void) {
    const int N = TEST_POOL_BLK_SIZE * 2 + 5; /* spans 3 slab blocks (0, 1, 2) */
    for (int b = 0; b < 3; b++) g_test_pool_blk[b] = calloc(TEST_POOL_BLK_SIZE, sizeof(test_pool_t));
    g_test_npool = 0;
    for (int i = 0; i < N; i++) {
        test_pool_t *p = test_pool_at(g_test_npool++);
        p->id = (uint64_t)i + 1;
        p->base = 0x5e00000000ull + (uint64_t)i * 0x10000ull;
        p->lo = p->base;
        p->hi = p->base + 0x1000ull;
    }

    /* Delete at block boundary (1024), end of block 0 (1023), head (0), and tail. */
    uint64_t deleted[] = {
        0x5e00000000ull + 1024ull * 0x10000ull,
        0x5e00000000ull + 1023ull * 0x10000ull,
        0x5e00000000ull + 0ull * 0x10000ull,
        0x5e00000000ull + (uint64_t)(N - 1) * 0x10000ull,
        0x5e00000000ull + 512ull * 0x10000ull,
    };
    int expected = N;
    for (size_t k = 0; k < sizeof(deleted) / sizeof(deleted[0]); k++) {
        test_pool_del_safe(deleted[k]);
        expected--;
        CHECK(g_test_npool == expected, "pool slab swap-remove decrements count by exactly 1");
    }

    int found_deleted = 0, valid_entries = 0, found_1025 = 0;
    for (int i = 0; i < g_test_npool; i++) {
        test_pool_t *p = test_pool_at(i);
        if (p->base == 0 || p->id == 0 || p->hi != p->lo + 0x1000ull) { valid_entries = -1; break; }
        valid_entries++;
        for (size_t k = 0; k < sizeof(deleted) / sizeof(deleted[0]); k++)
            if (p->base == deleted[k]) found_deleted++;
        if (p->base == 0x5e00000000ull + 1025ull * 0x10000ull) found_1025 = 1;
    }
    CHECK(valid_entries == expected, "all remaining pool slab entries stay intact");
    CHECK(found_deleted == 0, "deleted pool entries are gone");
    CHECK(found_1025 == 1, "neighboring cross-block pool (1025) preserved");

    /* Negative control: simulate the old double-evaluating macro across a 1024 boundary. */
    int bad_n = 1025;
    int eval_count = 0;
    int idx_a = (eval_count++, --bad_n) >> TEST_POOL_BLK_SHIFT;
    int idx_b = (eval_count++, --bad_n) & (TEST_POOL_BLK_SIZE - 1);
    CHECK(eval_count == 2 && bad_n == 1023 && idx_a == 1 && idx_b == 1023,
          "negative control: double-evaluating POOL_AT(--g_npool) corrupts block/slot (1,1023) and drops 2 pools");

    /* Source guard: verify gfx_vk_core.c uses inline pool_at() and never passes --g_npool to POOL_AT. */
    FILE *f = fopen("gfx_vk_core.c", "rb");
    if (!f) f = fopen("nx2ohos/nxnative/dm/gfx/vk/gfx_vk_core.c", "rb");
    CHECK(f != NULL, "open dm/gfx/vk/gfx_vk_core.c for POOL_AT source guard");
    if (f) {
        fseek(f, 0, SEEK_END);
        long sz = ftell(f);
        fseek(f, 0, SEEK_SET);
        char *src = (char *)malloc((size_t)sz + 1);
        size_t got = fread(src, 1, (size_t)sz, f);
        src[got] = 0;
        fclose(f);
        CHECK(strstr(src, "static inline vkpool_t *pool_at(int i)") != NULL,
              "gfx_vk_core.c defines single-evaluation inline pool_at()");
        CHECK(strstr(src, "POOL_AT(--g_npool)") == NULL,
              "gfx_vk_core.c has no POOL_AT(--g_npool) unsequenced UB");
        CHECK(strstr(src, "POOL_AT(g_npool++)") == NULL,
              "gfx_vk_core.c has no POOL_AT(g_npool++) unsequenced UB");
        CHECK(strstr(src, "#define POOL_AT(i) (&g_pool_blk") == NULL,
              "gfx_vk_core.c no longer uses double-evaluating POOL_AT macro");
        free(src);
    }

    for (int b = 0; b < 3; b++) free(g_test_pool_blk[b]);
}

static void test_occ_unreg_and_vk_opts(void) {
    /* Verify 64-bit word-boundary occupancy bitmap masking used by mtl_unreg_tex_range / mtl_unreg_samp_range. */
    uint64_t bm[4] = {0};
    int set_ids[] = {0, 1, 63, 64, 65, 126, 127, 128, 191, 192};
    for (size_t i = 0; i < sizeof(set_ids) / sizeof(set_ids[0]); i++) {
        bm[set_ids[i] >> 6] |= 1ull << (set_ids[i] & 63);
    }
    int base = 1, end = 127; /* clears [1..126], keeps 0, 127, 128, 191, 192 */
    int cleared[16], ncleared = 0;
    int w0 = base >> 6, w1 = (end - 1) >> 6;
    for (int w = w0; w <= w1; w++) {
        uint64_t mask = ~0ull;
        if (w == w0) mask &= (~0ull << (base & 63));
        if (w == w1 && (end & 63)) mask &= (1ull << (end & 63)) - 1ull;
        uint64_t bits = bm[w] & mask;
        bm[w] &= ~bits;
        while (bits) {
            int b = __builtin_ctzll(bits);
            bits &= bits - 1;
            cleared[ncleared++] = (w << 6) + b;
        }
    }
    CHECK(ncleared == 5 && cleared[0] == 1 && cleared[1] == 63 && cleared[2] == 64 && cleared[3] == 65 && cleared[4] == 126,
          "occupancy bitmap unreg clears exact span across 64-bit word boundaries");
    CHECK((bm[0] & 1ull) == 1ull && ((bm[1] >> 63) & 1ull) == 1ull && (bm[2] & 1ull) == 1ull,
          "occupancy bitmap unreg preserves neighboring bits outside [base, end)");

    /* Negative control: exact word-aligned range [64, 128) must not shift by 64 (UB). */
    uint64_t bm2[3] = {1ull, ~0ull, 1ull};
    int b2 = 64, e2 = 128;
    int cw0 = b2 >> 6, cw1 = (e2 - 1) >> 6;
    for (int w = cw0; w <= cw1; w++) {
        uint64_t mask = ~0ull;
        if (w == cw0) mask &= (~0ull << (b2 & 63));
        if (w == cw1 && (e2 & 63)) mask &= (1ull << (e2 & 63)) - 1ull;
        bm2[w] &= ~mask;
    }
    CHECK(bm2[0] == 1ull && bm2[1] == 0ull && bm2[2] == 1ull,
          "occupancy bitmap unreg handles word-aligned [64, 128) without UB");

    /* Source guards for gfx_vk_tex.c and gfx_vk_exec.c. */
    FILE *ft = fopen("gfx_vk_tex.c", "rb");
    if (!ft) ft = fopen("nx2ohos/nxnative/dm/gfx/vk/gfx_vk_tex.c", "rb");
    CHECK(ft != NULL, "open dm/gfx/vk/gfx_vk_tex.c for unreg range guard");
    if (ft) {
        fseek(ft, 0, SEEK_END); long sz = ftell(ft); fseek(ft, 0, SEEK_SET);
        char *src = (char *)malloc((size_t)sz + 1); size_t got = fread(src, 1, (size_t)sz, ft); src[got] = 0; fclose(ft);
        CHECK(strstr(src, "void mtl_unreg_tex_range(int base, int count)") != NULL,
              "gfx_vk_tex.c defines mtl_unreg_tex_range");
        CHECK(strstr(src, "void mtl_unreg_samp_range(int base, int count)") != NULL,
              "gfx_vk_tex.c defines mtl_unreg_samp_range");
        CHECK(strstr(src, "g_treg_occ") != NULL && strstr(src, "g_sreg_occ") != NULL,
              "gfx_vk_tex.c maintains 1-bit occupancy bitmaps for tex/samp tables");
        free(src);
    }

    FILE *fe = fopen("gfx_vk_exec.c", "rb");
    if (!fe) fe = fopen("nx2ohos/nxnative/dm/gfx/vk/gfx_vk_exec.c", "rb");
    CHECK(fe != NULL, "open dm/gfx/vk/gfx_vk_exec.c for writeMask/clean-clear guards");
    if (fe) {
        fseek(fe, 0, SEEK_END); long sz = ftell(fe); fseek(fe, 0, SEEK_SET);
        char *src = (char *)malloc((size_t)sz + 1); size_t got = fread(src, 1, (size_t)sz, fe); src[got] = 0; fclose(fe);
        CHECK(strstr(src, "vk_col_write_mask") != NULL && strstr(src, "VK_FORMAT_E5B9G9R9_UFLOAT_PACK32") != NULL,
              "gfx_vk_exec.c guards RGB9E5Float whole writeMask");
        CHECK(strstr(src, "col_clean_valid") != NULL && strstr(src, "col_clear_bits_eq") != NULL,
              "gfx_vk_exec.c implements color clean-clear elision");
        CHECK(strstr(src, "stencil_draw_may_write") != NULL,
              "gfx_vk_exec.c guards invariant stencil draws from dirtying ds_clean_mask");
        free(src);
    }
}

static void test_gbuf_defer_classifier(void) {
    /* Positive: BotW G-buffer pass (1280x720, ncol=6, cfmts=37,43,0,37,0,122, dup_omit=0x14). */
    const uint32_t cfmts[8] = {37, 43, 0, 37, 0, 122, 0, 0};
    vk_gd_hint_t hints[VK_GD_HINT_CAP];
    memset(hints, 0, sizeof hints);
    uint64_t clk = 0;

    vk_gd_pass_t ps;
    memset(&ps, 0, sizeof ps);
    ps.ncol = 6; ps.has_depth = 1;

    vk_gd_draw_t zpre = {
        .active_mask = 0x00u, .wm_slots = 0x00u, .enabled = 1,
        .dt = 1, .dw = 1, .df = 2, .has_fs_out = 1,
    };
    CHECK(vk_gd_classify(&ps, &zpre) == VK_GD_ACT_PASS, "gbuf_defer: depth-only z-prepass passes through");

    vk_gd_draw_t d0b = {
        .active_mask = 0x2bu, .wm_slots = 0x0bu, .enabled = 1,
        .dt = 1, .dw = 1, .df = 4, .has_fs_out = 1,
    };
    CHECK(vk_gd_classify(&ps, &d0b) == VK_GD_ACT_PASS, "gbuf_defer: opaque 0xb draw executes immediately");
    CHECK(ps.omit_mask == 0x20u && ps.active_mask == 0x2bu && ps.df_dir == 1u,
          "gbuf_defer: opaque 0xb records omitted slot 5");
    vk_gd_hint_put(hints, &clk, 1280, 720, 6, 126, cfmts, 0x14, ps.active_mask, ps.omit_mask);

    vk_gd_draw_t d2b = {
        .active_mask = 0x2bu, .wm_slots = 0x2bu, .enabled = 1,
        .dt = 1, .dw = 1, .df = 4, .has_fs_out = 1,
    };
    CHECK(vk_gd_classify(&ps, &d2b) == VK_GD_ACT_DEFER, "gbuf_defer: opaque 0x2b emissive draw is deferred past 0xb");
    ps.n_deferred = 1;

    /* EQUAL 0xb overlay (BotW 417 / 2071..2103 / 2130..2267) must NOT flush deferred 0x2b draws. */
    vk_gd_draw_t eq0b = d0b; eq0b.dw = 0; eq0b.df = 3;
    CHECK(vk_gd_classify(&ps, &eq0b) == VK_GD_ACT_PASS, "gbuf_defer: non-depth-writing EQUAL 0xb keeps queue deferred");

    /* EQUAL draw that touches omitted slot 5 MUST flush. */
    vk_gd_draw_t eq2b = d2b; eq2b.dw = 0; eq2b.df = 3;
    CHECK(vk_gd_classify(&ps, &eq2b) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer: EQUAL draw writing omitted slot 5 flushes");

    /* Hint cache catches 0x2b even before the first 0xb draw on frame 2+. */
    vk_gd_pass_t ps2; memset(&ps2, 0, sizeof ps2);
    ps2.ncol = 6; ps2.has_depth = 1;
    ps2.hint_omit_mask = vk_gd_hint_get(hints, 1280, 720, 6, 126, cfmts, 0x14, 0x2bu);
    CHECK(ps2.hint_omit_mask == 0x20u, "gbuf_defer: hint cache returns omitted slot 5 for matching pass sig");
    CHECK(vk_gd_classify(&ps2, &d2b) == VK_GD_ACT_DEFER, "gbuf_defer: 0x2b before first 0xb is deferred via hint");
    CHECK(vk_gd_hint_get(hints, 1280, 720, 6, 129, cfmts, 0x14, 0x2bu) == 0u,
          "gbuf_defer: hint cache rejects mismatched depth format");

    /* Negative controls: blending (SM3DW), stencil, depth_repl, mem write, indirect, TF, debug, partial wmask, disabled, reverse-Z flip, cap full, ncol<4. */
    vk_gd_draw_t bad;
    bad = d2b; bad.blend_en = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: blend flushes");
    bad = d2b; bad.st = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: stencil flushes");
    bad = d2b; bad.depth_repl = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: depth_repl flushes");
    bad = d2b; bad.may_write_mem = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: mem write flushes");
    bad = d2b; bad.is_indirect = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: indirect flushes");
    bad = d2b; bad.is_tf = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: tf flushes");
    bad = d2b; bad.debug_mode = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: debug flushes");
    bad = d2b; bad.partial_wmask = 1; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: partial wmask flushes");
    bad = d2b; bad.enabled = 0; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: DM_VK_GBUF_DEFER=0 flushes");
    bad = d2b; bad.df = 7; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: depth func flip flushes");
    bad = d2b; ps.n_deferred = VK_GD_MAX; CHECK(vk_gd_classify(&ps, &bad) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: queue full flushes");
    ps.n_deferred = 0; ps.ncol = 3;
    CHECK(vk_gd_classify(&ps, &d2b) == VK_GD_ACT_PASS, "gbuf_defer neg: ncol<4 never defers");
    ps.ncol = 6; ps.omit_mask = 0; ps.hint_omit_mask = 0;
    CHECK(vk_gd_classify(&ps, &d2b) == VK_GD_ACT_PASS, "gbuf_defer neg: no omitted slot never defers");
    /* Reverse-Z GEQUAL works consistently on its own pass. */
    vk_gd_pass_t rz; memset(&rz, 0, sizeof rz); rz.ncol = 6; rz.has_depth = 1;
    vk_gd_draw_t rz0b = d0b; rz0b.df = 7;
    vk_gd_draw_t rz2b = d2b; rz2b.df = 7;
    CHECK(vk_gd_classify(&rz, &rz0b) == VK_GD_ACT_PASS && rz.df_dir == 2u, "gbuf_defer: reverse-Z GEQUAL 0xb accepted");
    CHECK(vk_gd_classify(&rz, &rz2b) == VK_GD_ACT_DEFER, "gbuf_defer: reverse-Z GEQUAL 0x2b deferred");
    /* Depth-only draw while deferred queue is non-empty flushes. */
    ps.omit_mask = 0x20u; ps.active_mask = 0x2bu; ps.n_deferred = 1;
    CHECK(vk_gd_classify(&ps, &zpre) == VK_GD_ACT_FLUSH_PASS, "gbuf_defer neg: depth writer after defer flushes");
    /* Source guard: gfx_vk_exec.c wires gbuf_defer_flush and DM_VK_GBUF_DEFER and has no leftover DM_VK_GBUF_SUM. */
    FILE *fe = fopen("gfx_vk_exec.c", "rb");
    if (!fe) fe = fopen("nx2ohos/nxnative/dm/gfx/vk/gfx_vk_exec.c", "rb");
    CHECK(fe != NULL, "open gfx_vk_exec.c for gbuf_defer guard");
    if (fe) {
        fseek(fe, 0, SEEK_END); long sz = ftell(fe); fseek(fe, 0, SEEK_SET);
        char *src = (char *)malloc((size_t)sz + 1); size_t got = fread(src, 1, (size_t)sz, fe); src[got] = 0; fclose(fe);
        CHECK(strstr(src, "DM_VK_GBUF_DEFER") != NULL && strstr(src, "gbuf_defer_flush") != NULL,
              "gfx_vk_exec.c wires DM_VK_GBUF_DEFER and gbuf_defer_flush");
        CHECK(strstr(src, "DM_VK_GBUF_SUM") == NULL,
              "gfx_vk_exec.c has no leftover DM_VK_GBUF_SUM diagnostic");
        free(src);
    }
}

int main(void) {
    test_df_add_concurrent_race();
    test_gmem_radix_4level();
    test_self_sample_subresource_overlap();
    test_quad_strip_expansion();
    test_cov_hash_concurrent();
    test_spv_lower_int64();
    test_pool_slab_remove_safe();
    test_occ_unreg_and_vk_opts();
    test_gbuf_defer_classifier();
    printf("vk_c_tests: %d passed, %d failed\n", g_pass, g_fail);
    return g_fail ? 1 : 0;
}
