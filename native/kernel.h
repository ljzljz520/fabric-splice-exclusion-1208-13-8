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

const char *ck_version(void);

#ifdef __cplusplus
}
#endif

#endif
