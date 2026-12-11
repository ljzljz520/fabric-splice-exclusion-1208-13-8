#include "kernel.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdio.h>

#define CK_EPS 1e-9
#define CK_PAR_EPS 1e-12
/* Pair-of-int32 cell key encoding, offset so negative cell coords stay
 * collision-free. The values are far beyond any realistic roll extent. */
#define CK_GRID_OFF 100000
#define CK_GRID_STRIDE 1000000LL
#define CK_GRID_KEY(cx, cy) \
    (((int64_t)(cx) + CK_GRID_OFF) * CK_GRID_STRIDE + \
     ((int64_t)(cy) + CK_GRID_OFF))

typedef struct { double x1, y1, x2, y2; int32_t zone; } ck_edge;

typedef struct {
    int64_t key;
    int32_t start;
    int32_t count;
} ck_cell;

typedef struct {
    int64_t key;
    int32_t edge;
} ck_centry;

typedef struct {
    /* zone polygons */
    double *zxy;
    int32_t *zoff;
    int32_t nz;
    /* zone edges */
    ck_edge *edges;
    int32_t nedges;
    /* grid: sorted cell table + retained sorted cell entries */
    double cellsize;
    ck_cell *cells;
    int32_t ncells;
    ck_centry *centries;
    /* edge marks for candidate deduplication */
    int32_t *marks;
    int32_t stamp;
    /* bounds */
    double xmin, ymin, xmax, ymax;
} ck_scene;

static double ck_dot(double ax, double ay, double bx, double by) {
    return ax * bx + ay * by;
}

static double ck_cross(double ax, double ay, double bx, double by) {
    return ax * by - ay * bx;
}

static double ck_clamp(double v, double lo, double hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* Closed-segment intersection. For proper crossings/touches the point is the
 * geometric intersection; for collinear overlaps the lexicographically
 * smallest endpoint of the overlap is returned. */
static int ck_seg_intersect(double x1, double y1, double x2, double y2,
                            double x3, double y3, double x4, double y4,
                            double *ix, double *iy) {
    double rx = x2 - x1, ry = y2 - y1;
    double sx = x4 - x3, sy = y4 - y3;
    double qx = x3 - x1, qy = y3 - y1;
    double rxs = ck_cross(rx, ry, sx, sy);
    double rlen2 = rx * rx + ry * ry;
    double slen2 = sx * sx + sy * sy;
    double scale = sqrt(rlen2) * sqrt(slen2);
    if (scale == 0.0) return 0;

    if (fabs(rxs) <= CK_PAR_EPS * scale) {
        double qlen = sqrt(qx * qx + qy * qy);
        if (fabs(ck_cross(qx, qy, rx, ry)) >
            CK_PAR_EPS * sqrt(rlen2) * (qlen + CK_EPS))
            return 0;
        if (rlen2 <= CK_EPS) return 0;
        double t1 = ck_dot(qx, qy, rx, ry) / rlen2;
        double t2 = ck_dot(x4 - x1, y4 - y1, rx, ry) / rlen2;
        double lo = t1 < t2 ? t1 : t2;
        double hi = t1 > t2 ? t1 : t2;
        if (lo > 1.0 + CK_EPS || hi < -CK_EPS) return 0;
        lo = ck_clamp(lo, 0.0, 1.0);
        hi = ck_clamp(hi, 0.0, 1.0);
        double pax = x1 + lo * rx, pay = y1 + lo * ry;
        double pbx = x1 + hi * rx, pby = y1 + hi * ry;
        if (pbx < pax || (pbx == pax && pby < pay)) {
            *ix = pbx; *iy = pby;
        } else {
            *ix = pax; *iy = pay;
        }
        return 1;
    }

    double t = ck_cross(qx, qy, sx, sy) / rxs;
    double u = ck_cross(qx, qy, rx, ry) / rxs;
    if (t < -CK_EPS || t > 1.0 + CK_EPS || u < -CK_EPS || u > 1.0 + CK_EPS)
        return 0;
    t = ck_clamp(t, 0.0, 1.0);
    *ix = x1 + t * rx;
    *iy = y1 + t * ry;
    return 1;
}

/* Minimum distance between two segments; the closest point on the first
 * (piece) segment is returned in (px, py). Arithmetic order matches the
 * Python reference implementation. */
static double ck_seg_seg_dist(double x1, double y1, double x2, double y2,
                              double x3, double y3, double x4, double y4,
                              double *px, double *py) {
    double ux = x2 - x1, uy = y2 - y1;
    double vx = x4 - x3, vy = y4 - y3;
    double wx = x1 - x3, wy = y1 - y3;
    double a = ck_dot(ux, uy, ux, uy);
    double b = ck_dot(ux, uy, vx, vy);
    double c = ck_dot(vx, vy, vx, vy);
    double d = ck_dot(ux, uy, wx, wy);
    double e = ck_dot(vx, vy, wx, wy);
    double s, t;
    if (a <= CK_EPS || c <= CK_EPS) {
        *px = x1; *py = y1;
        double dx = x1 - x3, dy = y1 - y3;
        return sqrt(dx * dx + dy * dy);
    }
    double denom = a * c - b * b;
    if (denom != 0.0)
        s = ck_clamp((b * e - c * d) / denom, 0.0, 1.0);
    else
        s = 0.0;
    t = (b * s + e) / c;
    if (t < 0.0) {
        t = 0.0;
        s = ck_clamp(-d / a, 0.0, 1.0);
    } else if (t > 1.0) {
        t = 1.0;
        s = ck_clamp((b - d) / a, 0.0, 1.0);
    }
    double p1x = x1 + s * ux, p1y = y1 + s * uy;
    double p2x = x3 + t * vx, p2y = y3 + t * vy;
    *px = p1x; *py = p1y;
    double dx = p1x - p2x, dy = p1y - p2y;
    return sqrt(dx * dx + dy * dy);
}

static int ck_point_in_poly(double px, double py,
                            const double *xy, int32_t start, int32_t nv) {
    int inside = 0;
    for (int32_t i = 0, j = nv - 1; i < nv; j = i++) {
        double xi = xy[2 * (start + i)], yi = xy[2 * (start + i) + 1];
        double xj = xy[2 * (start + j)], yj = xy[2 * (start + j) + 1];
        if (((yi > py) != (yj > py)) &&
            (px < (xj - xi) * (py - yi) / (yj - yi) + xi))
            inside = !inside;
    }
    return inside;
}

static int cmp_centry(const void *pa, const void *pb) {
    const ck_centry *a = (const ck_centry *)pa;
    const ck_centry *b = (const ck_centry *)pb;
    if (a->key < b->key) return -1;
    if (a->key > b->key) return 1;
    if (a->edge < b->edge) return -1;
    if (a->edge > b->edge) return 1;
    return 0;
}

/* Supercover rasterization of one segment into cell entries. */
static void ck_rasterize_edge(ck_scene *sc, int32_t ei,
                              double x1, double y1, double x2, double y2,
                              ck_centry **entries, int32_t *n, int32_t *cap) {
    double h = sc->cellsize;
    int32_t cx = (int32_t)floor(x1 / h), cy = (int32_t)floor(y1 / h);
    int32_t ex = (int32_t)floor(x2 / h), ey = (int32_t)floor(y2 / h);
    int32_t sx = x2 > x1 ? 1 : (x2 < x1 ? -1 : 0);
    int32_t sy = y2 > y1 ? 1 : (y2 < y1 ? -1 : 0);
    double dx = x2 - x1, dy = y2 - y1;
    double tdx = sx != 0 ? h / fabs(dx) : 1e300;
    double tdy = sy != 0 ? h / fabs(dy) : 1e300;
    double boundary_x = (cx + (sx > 0 ? 1 : 0)) * h;
    double boundary_y = (cy + (sy > 0 ? 1 : 0)) * h;
    double tmx = sx != 0 ? (boundary_x - x1) / dx : 1e300;
    double tmy = sy != 0 ? (boundary_y - y1) / dy : 1e300;
    for (;;) {
        if (*n == *cap) {
            *cap = *cap ? *cap * 2 : 16;
            *entries = (ck_centry *)realloc(*entries,
                                            (size_t)(*cap) * sizeof(ck_centry));
        }
        (*entries)[*n].key = CK_GRID_KEY(cx, cy);
        (*entries)[*n].edge = ei;
        (*n)++;
        if (cx == ex && cy == ey) break;
        if (tmx < tmy) { cx += sx; tmx += tdx; }
        else           { cy += sy; tmy += tdy; }
    }
}

ck_handle ck_scene_new(const double *zone_xy, int32_t nv,
                       const int32_t *zone_offsets, int32_t nz,
                       double cell_size) {
    ck_scene *sc = (ck_scene *)calloc(1, sizeof(ck_scene));
    sc->cellsize = cell_size > 0 ? cell_size : 250.0;
    sc->nz = nz;
    sc->zxy = (double *)malloc((size_t)nv * 2 * sizeof(double));
    memcpy(sc->zxy, zone_xy, (size_t)nv * 2 * sizeof(double));
    sc->zoff = (int32_t *)malloc((size_t)(nz + 1) * sizeof(int32_t));
    memcpy(sc->zoff, zone_offsets, (size_t)(nz + 1) * sizeof(int32_t));

    int32_t ne = 0;
    for (int32_t z = 0; z < nz; z++) ne += sc->zoff[z + 1] - sc->zoff[z];
    sc->nedges = ne;
    sc->edges = (ck_edge *)malloc((size_t)ne * sizeof(ck_edge));
    sc->marks = (int32_t *)calloc((size_t)ne, sizeof(int32_t));

    sc->xmin = sc->ymin = 1e300;
    sc->xmax = sc->ymax = -1e300;
    int32_t ei = 0;
    for (int32_t z = 0; z < nz; z++) {
        int32_t s = sc->zoff[z], k = sc->zoff[z + 1] - s;
        for (int32_t i = 0; i < k; i++) {
            double ax = sc->zxy[2 * (s + i)];
            double ay = sc->zxy[2 * (s + i) + 1];
            double bx = sc->zxy[2 * (s + ((i + 1) % k))];
            double by = sc->zxy[2 * (s + ((i + 1) % k)) + 1];
            sc->edges[ei].x1 = ax; sc->edges[ei].y1 = ay;
            sc->edges[ei].x2 = bx; sc->edges[ei].y2 = by;
            sc->edges[ei].zone = z;
            ei++;
            if (ax < sc->xmin) sc->xmin = ax;
            if (ay < sc->ymin) sc->ymin = ay;
            if (ax > sc->xmax) sc->xmax = ax;
            if (ay > sc->ymax) sc->ymax = ay;
            if (bx < sc->xmin) sc->xmin = bx;
            if (by < sc->ymin) sc->ymin = by;
            if (bx > sc->xmax) sc->xmax = bx;
            if (by > sc->ymax) sc->ymax = by;
        }
    }

    ck_centry *entries = NULL;
    int32_t nent = 0, cap = 0;
    for (int32_t e = 0; e < ne; e++) {
        ck_rasterize_edge(sc, e,
                          sc->edges[e].x1, sc->edges[e].y1,
                          sc->edges[e].x2, sc->edges[e].y2,
                          &entries, &nent, &cap);
    }
    qsort(entries, (size_t)nent, sizeof(ck_centry), cmp_centry);
    sc->centries = entries;

    int32_t ncells = 0;
    for (int32_t i = 0; i < nent; i++)
        if (i == 0 || entries[i].key != entries[i - 1].key) ncells++;
    sc->ncells = ncells;
    sc->cells = (ck_cell *)malloc((size_t)ncells * sizeof(ck_cell));
    int32_t ci = -1;
    for (int32_t i = 0; i < nent; i++) {
        if (i == 0 || entries[i].key != entries[i - 1].key) {
            ci++;
            sc->cells[ci].key = entries[i].key;
            sc->cells[ci].start = i;
            sc->cells[ci].count = 1;
        } else {
            sc->cells[ci].count++;
        }
    }
    return (ck_handle)sc;
}

void ck_scene_free(ck_handle scene) {
    ck_scene *sc = (ck_scene *)scene;
    if (!sc) return;
    free(sc->zxy);
    free(sc->zoff);
    free(sc->edges);
    free(sc->cells);
    free(sc->centries);
    free(sc->marks);
    free(sc);
}

void ck_scene_bounds(ck_handle scene,
                     double *xmin, double *ymin,
                     double *xmax, double *ymax) {
    ck_scene *sc = (ck_scene *)scene;
    *xmin = sc->xmin; *ymin = sc->ymin;
    *xmax = sc->xmax; *ymax = sc->ymax;
}

static int cmp_int64(const void *pa, const void *pb) {
    int64_t a = *(const int64_t *)pa, b = *(const int64_t *)pb;
    return (a > b) - (a < b);
}

/* Candidate zone edge indices whose grid cells intersect the query box. */
static int32_t ck_candidate_edges(ck_scene *sc,
                                  double qx0, double qy0,
                                  double qx1, double qy1,
                                  int32_t *cand) {
    if (sc->ncells == 0 || qx1 < sc->xmin || qx0 > sc->xmax ||
        qy1 < sc->ymin || qy0 > sc->ymax)
        return 0;
    double h = sc->cellsize;
    int32_t cx0 = (int32_t)floor(qx0 / h), cx1 = (int32_t)floor(qx1 / h);
    int32_t cy0 = (int32_t)floor(qy0 / h), cy1 = (int32_t)floor(qy1 / h);
    int32_t nkeys = (cx1 - cx0 + 1) * (cy1 - cy0 + 1);
    int64_t *keys = (int64_t *)malloc((size_t)nkeys * sizeof(int64_t));
    int32_t nk = 0;
    for (int32_t cx = cx0; cx <= cx1; cx++)
        for (int32_t cy = cy0; cy <= cy1; cy++)
            keys[nk++] = CK_GRID_KEY(cx, cy);
    qsort(keys, (size_t)nk, sizeof(int64_t), cmp_int64);

    sc->stamp++;
    int32_t n = 0;
    for (int32_t k = 0; k < nk; k++) {
        int32_t lo = 0, hi = sc->ncells - 1, found = -1;
        while (lo <= hi) {
            int32_t mid = (lo + hi) / 2;
            if (sc->cells[mid].key == keys[k]) { found = mid; break; }
            if (sc->cells[mid].key < keys[k]) lo = mid + 1;
            else hi = mid - 1;
        }
        if (found < 0) continue;
        const ck_cell *cell = &sc->cells[found];
        for (int32_t q = cell->start; q < cell->start + cell->count; q++) {
            int32_t e = sc->centries[q].edge;
            if (sc->marks[e] != sc->stamp) {
                sc->marks[e] = sc->stamp;
                cand[n++] = e;
            }
        }
    }
    free(keys);
    return n;
}

/* Per-zone accumulator. bk: 0 none, 1 crossing, 2 contained, 3 near only. */
int32_t ck_check_all(ck_handle scene,
                     const double *piece_xy,
                     const int32_t *piece_offsets,
                     const double *margins,
                     int32_t n_pieces,
                     ck_result *result_out) {
    ck_scene *sc = (ck_scene *)scene;
    int32_t *cand = (int32_t *)malloc((size_t)sc->nedges * sizeof(int32_t));
    int32_t *cand_zones = (int32_t *)malloc((size_t)sc->nz * sizeof(int32_t));
    double *bd = (double *)malloc((size_t)sc->nz * sizeof(double));
    double *bpx = (double *)malloc((size_t)sc->nz * sizeof(double));
    double *bpy = (double *)malloc((size_t)sc->nz * sizeof(double));
    int32_t *bk = (int32_t *)malloc((size_t)sc->nz * sizeof(int32_t));

    for (int32_t p = 0; p < n_pieces; p++) {
        int32_t s = piece_offsets[p], k = piece_offsets[p + 1] - s;
        double m = margins[p];
        double pxmin = 1e300, pymin = 1e300, pxmax = -1e300, pymax = -1e300;
        for (int32_t i = 0; i < k; i++) {
            double x = piece_xy[2 * (s + i)], y = piece_xy[2 * (s + i) + 1];
            if (x < pxmin) pxmin = x;
            if (y < pymin) pymin = y;
            if (x > pxmax) pxmax = x;
            if (y > pymax) pymax = y;
        }
        for (int32_t z = 0; z < sc->nz; z++) {
            bd[z] = 1e300; bk[z] = 0; bpx[z] = 0.0; bpy[z] = 0.0;
        }
        int32_t nc = ck_candidate_edges(sc,
                                        pxmin - m, pymin - m,
                                        pxmax + m, pymax + m, cand);

        /* Distinct candidate zones, in ascending id order. The per-piece work
         * stays proportional to candidate count, never to the whole roll. */
        int32_t ncz = 0;
        for (int32_t ci2 = 0; ci2 < nc; ci2++) {
            int32_t z = sc->edges[cand[ci2]].zone;
            int32_t seen = 0;
            for (int32_t q = 0; q < ncz; q++)
                if (cand_zones[q] == z) { seen = 1; break; }
            if (!seen) cand_zones[ncz++] = z;
        }

        for (int32_t i = 0; i < k; i++) {
            double ax = piece_xy[2 * (s + i)];
            double ay = piece_xy[2 * (s + i) + 1];
            double bx = piece_xy[2 * (s + ((i + 1) % k))];
            double by = piece_xy[2 * (s + ((i + 1) % k)) + 1];
            for (int32_t ci2 = 0; ci2 < nc; ci2++) {
                const ck_edge *ed = &sc->edges[cand[ci2]];
                int32_t z = ed->zone;
                double ix, iy;
                if (ck_seg_intersect(ax, ay, bx, by,
                                     ed->x1, ed->y1, ed->x2, ed->y2,
                                     &ix, &iy)) {
                    if (bk[z] != 1 ||
                        ix < bpx[z] || (ix == bpx[z] && iy < bpy[z])) {
                        bd[z] = 0.0; bpx[z] = ix; bpy[z] = iy; bk[z] = 1;
                    }
                } else if (bk[z] != 1) {
                    double qpx, qpy;
                    double d = ck_seg_seg_dist(ax, ay, bx, by,
                                               ed->x1, ed->y1,
                                               ed->x2, ed->y2,
                                               &qpx, &qpy);
                    if (bk[z] == 0 || d < bd[z] - CK_EPS ||
                        (fabs(d - bd[z]) <= CK_EPS &&
                         (qpx < bpx[z] ||
                          (qpx == bpx[z] && qpy < bpy[z])))) {
                        bd[z] = d; bpx[z] = qpx; bpy[z] = qpy;
                        if (bk[z] == 0) bk[z] = 3;
                    }
                }
            }
        }

        /* Containment: vertices tested only against candidate zones. */
        for (int32_t i = 0; i < k; i++) {
            double vx = piece_xy[2 * (s + i)];
            double vy = piece_xy[2 * (s + i) + 1];
            for (int32_t qi = 0; qi < ncz; qi++) {
                int32_t z = cand_zones[qi];
                if (bk[z] == 1) continue;
                if (ck_point_in_poly(vx, vy, sc->zxy, sc->zoff[z],
                                     sc->zoff[z + 1] - sc->zoff[z])) {
                    if (bk[z] != 2 ||
                        vx < bpx[z] || (vx == bpx[z] && vy < bpy[z])) {
                        bd[z] = 0.0; bpx[z] = vx; bpy[z] = vy; bk[z] = 2;
                    }
                }
            }
        }

        ck_result *r = &result_out[p];
        r->piece_id = p;
        r->kind = 0;
        r->zone_id = -1;
        r->dist = -1.0;
        r->vx = 0.0;
        r->vy = 0.0;
        for (int32_t qi = 0; qi < ncz; qi++) {
            int32_t z = cand_zones[qi];
            if (bk[z] == 0) continue;
            int violates = (bk[z] == 1 || bk[z] == 2) ||
                           (bk[z] == 3 && bd[z] < m - CK_EPS);
            int kind_code = bk[z] == 3 ? 3 : bk[z];
            int take = 0;
            if (r->zone_id < 0) {
                take = 1;
            } else if (bd[z] < r->dist - CK_EPS) {
                take = 1;
            } else if (fabs(bd[z] - r->dist) <= CK_EPS) {
                if (bpx[z] < r->vx || (bpx[z] == r->vx && bpy[z] < r->vy) ||
                    (bpx[z] == r->vx && bpy[z] == r->vy &&
                     (kind_code < (r->kind == 0 ? 3 : r->kind) ||
                      (kind_code == (r->kind == 0 ? 3 : r->kind) &&
                       z < r->zone_id))))
                    take = 1;
            }
            if (take) {
                r->dist = bd[z];
                r->vx = bpx[z];
                r->vy = bpy[z];
                r->zone_id = z;
                if (violates)
                    r->kind = (bk[z] == 3) ? 1 : bk[z];
                else
                    r->kind = 0;
            }
        }
        if (r->zone_id >= 0 && r->kind == 0 && r->dist < m - CK_EPS)
            r->kind = 1;
    }
    free(cand);
    free(cand_zones);
    free(bd);
    free(bpx);
    free(bpy);
    free(bk);
    return 0;
}

/* ---- remnant-roll occupancy query ---- */

/* Sutherland-Hodgman clip of one polygon against a single half-plane,
 * walking the polygon segment by segment and emitting the exact crossing
 * point wherever an edge intersects the boundary. axis 0 clips on x,
 * axis 1 on y; keep_le keeps coord <= bound, otherwise coord >= bound. */
static int32_t ck_clip_half_plane(const double *in_xy, int32_t n_in,
                                  double *out_xy, int axis, double bound,
                                  int keep_le) {
    int32_t n_out = 0;
    for (int32_t i = 0; i < n_in; i++) {
        int32_t j = (i + 1 < n_in) ? i + 1 : 0;
        double ax = in_xy[2 * i], ay = in_xy[2 * i + 1];
        double bx = in_xy[2 * j], by = in_xy[2 * j + 1];
        double ac = axis == 0 ? ax : ay;
        double bc = axis == 0 ? bx : by;
        int ain = keep_le ? (ac <= bound) : (ac >= bound);
        int bin = keep_le ? (bc <= bound) : (bc >= bound);
        if (ain != bin) {
            double t = (bound - ac) / (bc - ac);
            out_xy[2 * n_out] = ax + t * (bx - ax);
            out_xy[2 * n_out + 1] = ay + t * (by - ay);
            n_out++;
        }
        if (bin) {
            out_xy[2 * n_out] = bx;
            out_xy[2 * n_out + 1] = by;
            n_out++;
        }
    }
    return n_out;
}

int32_t ck_roll_occupancy(const double *zone_xy,
                          const int32_t *zone_offsets, int32_t nz,
                          double roll_length, double roll_width,
                          ck_occ *out) {
    if (nz < 0 || roll_length < 0.0 || roll_width < 0.0) return 1;
    int32_t max_nv = 0;
    for (int32_t z = 0; z < nz; z++) {
        int32_t nv = zone_offsets[z + 1] - zone_offsets[z];
        if (nv > max_nv) max_nv = nv;
    }
    /* Each of the 4 clip passes at most doubles the vertex count. */
    int32_t cap = 16 * (max_nv + 4) + 16;
    double *buf_a = (double *)malloc((size_t)cap * 2 * sizeof(double));
    double *buf_b = (double *)malloc((size_t)cap * 2 * sizeof(double));
    if (!buf_a || !buf_b) {
        free(buf_a);
        free(buf_b);
        return 2;
    }

    for (int32_t z = 0; z < nz; z++) {
        int32_t s = zone_offsets[z];
        int32_t nv = zone_offsets[z + 1] - s;
        ck_occ *o = &out[z];
        o->zone_id = z;
        memcpy(buf_a, zone_xy + 2 * (ptrdiff_t)s,
               (size_t)nv * 2 * sizeof(double));
        double *src = buf_a, *dst = buf_b, *tmp;
        int32_t n = ck_clip_half_plane(src, nv, dst, 0, 0.0, 0);
        tmp = src; src = dst; dst = tmp;
        n = ck_clip_half_plane(src, n, dst, 0, roll_length, 1);
        tmp = src; src = dst; dst = tmp;
        n = ck_clip_half_plane(src, n, dst, 1, 0.0, 0);
        tmp = src; src = dst; dst = tmp;
        n = ck_clip_half_plane(src, n, dst, 1, roll_width, 1);
        tmp = src; src = dst; dst = tmp;

        if (n < 3) {
            o->x0 = 1e300;
            o->x1 = -1e300;
            o->area = 0.0;
            continue;
        }
        double x0 = 1e300, x1 = -1e300, area2 = 0.0;
        for (int32_t i = 0; i < n; i++) {
            int32_t j = (i + 1 < n) ? i + 1 : 0;
            double xi = src[2 * i], yi = src[2 * i + 1];
            area2 += xi * src[2 * j + 1] - src[2 * j] * yi;
            if (xi < x0) x0 = xi;
            if (xi > x1) x1 = xi;
        }
        o->area = fabs(area2) * 0.5;
        o->x0 = x0;
        o->x1 = x1;
    }
    free(buf_a);
    free(buf_b);
    return 0;
}

static int ck_cmp_occ(const void *pa, const void *pb) {
    const ck_occ *a = (const ck_occ *)pa;
    const ck_occ *b = (const ck_occ *)pb;
    if (a->x0 < b->x0) return -1;
    if (a->x0 > b->x0) return 1;
    if (a->x1 < b->x1) return -1;
    if (a->x1 > b->x1) return 1;
    return (a->zone_id > b->zone_id) - (a->zone_id < b->zone_id);
}

int32_t ck_roll_spans(const ck_occ *occ, int32_t nz, double roll_length,
                      ck_span *usable_out, int32_t max_usable,
                      ck_bspan *blocked_out, int32_t max_blocked,
                      int32_t *n_blocked_out) {
    ck_occ *tmp = NULL;
    if (nz > 0) {
        tmp = (ck_occ *)malloc((size_t)nz * sizeof(ck_occ));
        if (!tmp) return -1;
    }
    int32_t nb = 0;
    for (int32_t z = 0; z < nz; z++)
        if (occ[z].area > 0.0 && occ[z].x1 > occ[z].x0)
            tmp[nb++] = occ[z];
    if (nb > 1)
        qsort(tmp, (size_t)nb, sizeof(ck_occ), ck_cmp_occ);

    int32_t n_usable = 0, n_blocked = 0;
    double cursor = 0.0;
    int32_t i = 0;
    while (i < nb) {
        double b0 = tmp[i].x0, b1 = tmp[i].x1;
        int32_t z0 = tmp[i].zone_id, z1 = tmp[i].zone_id;
        i++;
        while (i < nb && tmp[i].x0 <= b1) {
            if (tmp[i].x1 > b1) {
                b1 = tmp[i].x1;
                z1 = tmp[i].zone_id;
            }
            i++;
        }
        if (b0 > cursor) {
            if (n_usable < max_usable) {
                usable_out[n_usable].x0 = cursor;
                usable_out[n_usable].x1 = b0;
            }
            n_usable++;
        }
        if (n_blocked < max_blocked) {
            blocked_out[n_blocked].x0 = b0;
            blocked_out[n_blocked].x1 = b1;
            blocked_out[n_blocked].z0 = z0;
            blocked_out[n_blocked].z1 = z1;
        }
        n_blocked++;
        if (b1 > cursor) cursor = b1;
    }
    if (roll_length > cursor) {
        if (n_usable < max_usable) {
            usable_out[n_usable].x0 = cursor;
            usable_out[n_usable].x1 = roll_length;
        }
        n_usable++;
    }
    free(tmp);
    if (n_blocked_out) *n_blocked_out = n_blocked;
    return n_usable;
}

int32_t ck_roll_review(const double *zone_xy,
                       const int32_t *zone_offsets, int32_t nz,
                       double roll_length, double roll_width,
                       ck_span *usable_out, int32_t max_usable,
                       ck_bspan *blocked_out, int32_t max_blocked,
                       int32_t *n_blocked_out,
                       double *occupied_area_out) {
    ck_occ *occ = (ck_occ *)malloc((size_t)(nz > 0 ? nz : 1) * sizeof(ck_occ));
    if (!occ) return -1;
    int32_t rc = ck_roll_occupancy(zone_xy, zone_offsets, nz,
                                   roll_length, roll_width, occ);
    if (rc != 0) {
        free(occ);
        return rc;
    }
    double area = 0.0;
    for (int32_t z = 0; z < nz; z++) area += occ[z].area;
    int32_t n_usable = ck_roll_spans(occ, nz, roll_length,
                                     usable_out, max_usable,
                                     blocked_out, max_blocked,
                                     n_blocked_out);
    free(occ);
    if (n_usable < 0) return n_usable;
    if (occupied_area_out) *occupied_area_out = area;
    return n_usable;
}

const char *ck_version(void) {
    return "cuttable-native-1.1";
}
