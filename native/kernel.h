#ifndef CUTTABLE_KERNEL_H
#define CUTTABLE_KERNEL_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Opaque scene handle */
typedef void *ck_handle;

/* Per-piece check result.
 * kind: 0 = clean (clears the forbidden zone with its safety margin)
 *       1 = boundary violation (piece boundary crosses the expanded seam band)
 *       2 = contained violation (the whole piece sits inside the forbidden zone)
 */
typedef struct {
    int32_t piece_id;
    int32_t kind;
    int32_t zone_id;
    double  dist;      /* minimum distance piece->zone polygon (mm, 0 when crossing) */
    double  vx;        /* first out-of-bounds point, mm */
    double  vy;
} ck_result;

ck_handle ck_scene_new(const double *zone_xy, int32_t nv,
                       const int32_t *zone_offsets, int32_t nz,
                       double cell_size);
void      ck_scene_free(ck_handle scene);

/* Check a batch of pieces. result_out must have room for n_pieces entries. */
int32_t   ck_check_all(ck_handle scene,
                       const double *piece_xy,
                       const int32_t *piece_offsets,
                       const double *margins,
                       int32_t n_pieces,
                       ck_result *result_out);

/* Scene extents, useful for UI centering / "back to origin" anchoring. */
void      ck_scene_bounds(ck_handle scene,
                          double *xmin, double *ymin,
                          double *xmax, double *ymax);

/* ---- remnant-roll occupancy query ----
 * A remnant roll is the rectangle [0, roll_length] x [0, roll_width]. Every
 * forbidden zone (diagonal splice seam, previously cut gap) is clipped
 * against that rectangle segment by segment, yielding the zone's actual
 * occupied interval along the roll and its actual swept area - never an
 * idealised rectangle. */
typedef struct {
    int32_t zone_id;
    double  x0;      /* first occupied mm along the roll (x0 > x1 when empty) */
    double  x1;      /* last occupied mm along the roll */
    double  area;    /* exact area of zone intersect roll, mm^2 */
} ck_occ;

/* A merged continuous usable span of the roll. */
typedef struct { double x0, x1; } ck_span;

/* A merged blocked span, tagged with the zones that set its two ends so the
 * review can attribute rejection reasons. */
typedef struct {
    double  x0, x1;
    int32_t z0;     /* zone whose footprint starts the span */
    int32_t z1;     /* zone whose footprint ends the span */
} ck_bspan;

/* Clip every zone polygon to the roll rectangle. out must hold nz entries. */
int32_t   ck_roll_occupancy(const double *zone_xy,
                            const int32_t *zone_offsets, int32_t nz,
                            double roll_length, double roll_width,
                            ck_occ *out);

/* Merge occupied footprints into usable spans (complement over
 * [0, roll_length]) and tagged blocked spans. usable_out must hold nz + 1
 * entries, blocked_out nz entries. Returns the usable span count and stores
 * the blocked span count in *n_blocked_out. */
int32_t   ck_roll_spans(const ck_occ *occ, int32_t nz, double roll_length,
                        ck_span *usable_out, int32_t max_usable,
                        ck_bspan *blocked_out, int32_t max_blocked,
                        int32_t *n_blocked_out);

/* One-call remnant review: merges the occupied footprints into usable and
 * tagged blocked spans and sums the exact swept area of every zone, in a
 * single boundary crossing. usable_out must hold nz + 1 entries,
 * blocked_out nz entries. Returns the usable span count; *n_blocked_out
 * receives the blocked span count and *occupied_area_out the total area of
 * zone intersect roll in mm^2. */
int32_t   ck_roll_review(const double *zone_xy,
                         const int32_t *zone_offsets, int32_t nz,
                         double roll_length, double roll_width,
                         ck_span *usable_out, int32_t max_usable,
                         ck_bspan *blocked_out, int32_t max_blocked,
                         int32_t *n_blocked_out,
                         double *occupied_area_out);

const char *ck_version(void);

#ifdef __cplusplus
}
#endif

#endif
