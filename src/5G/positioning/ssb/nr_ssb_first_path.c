#include "nr_pos_api.h"

#include <complex.h>
#include <math.h>

/* Variable projection for two specular paths with common delays and
 * independent complex gains per SSB symbol. Search in units of 1/(240*SCS)
 * around the measured main peak. No absolute time or earlier burst is used. */
enum { rows = NR_SSB_RE_ROWS, cols = NR_SSB_RE_COLS, radius = 8,
       subdivisions = 8, center = radius * subdivisions, steps = 2 * center };

typedef struct { double complex z[rows]; } projection_t;
typedef struct {
  const nr_chest_t *h;
  double count[rows];
  double origin;
} window_t;
typedef struct {
  double first, late, score;
  double p1, p2;
  double complex cross;
} pair_t;

static double power(double complex x)
{
  return creal(x)*creal(x) + cimag(x)*cimag(x);
}

/* Inner products against either the received LS samples or their sampling
 * mask. In particular the Gram matrix accounts for the PSS guard bands,
 * DM-RS comb and any omitted data REs separately for every symbol. */
static projection_t project(const window_t *w, double shift, int mask)
{
  const double angle = 2.0 * M_PI * (shift + (mask ? 0.0 : w->origin)) / cols;
  const double complex inc = cos(angle) + I*sin(angle);
  double complex phase = cos(-angle * (cols/2)) + I*sin(-angle * (cols/2));
  projection_t out = {0};
  for (int k = 0; k < cols; ++k, phase *= inc) {
    for (int s = 0; s < rows; ++s) {
      const int i = s*cols + k;
      if (!w->h->valid_re[i]) continue;
      if (mask) {
        out.z[s] += phase;
      } else {
        const cf32_t v = w->h->h_ls[i];
        out.z[s] += phase * (v.r + I*(double)v.i);
      }
    }
  }
  return out;
}

/* z = A^H y. Solve the two-by-two normal equations and maximize the
 * explained energy Re(z^H a). The conjugate of the positive-lag mask
 * projection is the off-diagonal Gram entry for the ordered delays. */
static pair_t solve(const window_t *w, double first, double late,
                    const projection_t *x, const projection_t *y, const projection_t *mask)
{
  pair_t fit = {.first = first, .late = late};
  for (int s = 0; s < rows; ++s) {
    const double n = w->count[s];
    const double complex g = conj(mask->z[s]) / n;
    const double det = 1.0 - power(g);
    if (det < 1e-5) return (pair_t){0};
    const double complex a = (x->z[s] - g*y->z[s]) / (n*det);
    const double complex b = (y->z[s] - conj(g)*x->z[s]) / (n*det);
    fit.score += creal(conj(x->z[s])*a + conj(y->z[s])*b);
    fit.p1 += n * power(a);
    fit.p2 += n * power(b);
    fit.cross += n * conj(a) * b;
  }
  return fit;
}

static pair_t search(const window_t *w, double *single)
{
  projection_t z[steps+1], mask[steps+1];
  for (int i = 0; i <= steps; ++i) {
    z[i] = project(w, (double)(i-center) / subdivisions, 0);
    mask[i] = project(w, (double)i / subdivisions, 1);
  }
  *single = 0;
  for (int s = 0; s < rows; ++s)
    *single += power(z[center].z[s]) / w->count[s];
  pair_t best = {0};
  for (int i = 0; i < steps; ++i) {
    for (int j = i+1; j <= steps; ++j) {
      const pair_t p = solve(w, (double)(i-center)/subdivisions,
                             (double)(j-center)/subdivisions, &z[i], &z[j], &mask[j-i]);
      if (p.score > best.score) best = p;
    }
  }
  /* Joint local refinement. Let unresolved pairs compete in the search,
   * then reject them rather than forcing the answer to a minimum gap. */
  for (double step = 0.5/subdivisions; step >= 1.0/16384; step *= 0.5) {
    for (int pass = 0; pass < 4; ++pass) {
      const pair_t prev = best;
      projection_t left[3], right[3], gram[5];
      for (int d = -1; d <= 1; ++d) {
        left[d+1] = project(w, prev.first + step*d, 0);
        right[d+1] = project(w, prev.late + step*d, 0);
      }
      for (int d = -2; d <= 2; ++d)
        gram[d+2] = project(w, prev.late - prev.first + step*d, 1);
      for (int i = -1; i <= 1; ++i) {
        for (int j = -1; j <= 1; ++j) {
          const double a = prev.first + step*i, b = prev.late + step*j;
          if ((!i && !j) || a < -radius || b > radius || b <= a) continue;
          const pair_t p = solve(w, a, b, &left[i+1], &right[j+1], &gram[j-i+2]);
          if (p.score > best.score) best = p;
        }
      }
      if (best.score == prev.score) break;
    }
  }
  return best;
}

int nr_ssb_first_path(const nr_chest_t *h, double fs_hz, double main_samp,
                      nr_ssb_path_fit_t *fit)
{
  if (!fit) return -1;
  *fit = (nr_ssb_path_fit_t){.main_samp = main_samp, .first_samp = main_samp,
                             .late_samp = main_samp, .reason = "invalid"};
  if (!h || !h->h_ls || !h->valid_re || h->n_re < rows*cols ||
      !isfinite(main_samp) || !isfinite(fs_hz) || fs_hz <= 0.0) return -1;
  const double unit = fs_hz / (cols * 1000.0 * nr_v0_get_ssb_scs_khz());
  if (unit <= 0 || fabs(main_samp / unit) > cols/2) return -1;
  window_t w = {.h = h, .origin = main_samp/unit};
  double energy = 0.0;
  for (int i = 0; i < rows*cols; ++i) {
    if (!h->valid_re[i]) continue;
    const cf32_t v = h->h_ls[i];
    if (!isfinite(v.r) || !isfinite(v.i)) return -1;
    energy += (double)v.r*v.r + (double)v.i*v.i;
    ++w.count[i/cols];
    ++fit->re_count;
  }
  if (!(energy > 0)) return -1;
  for (int s = 0; s < rows; ++s) {
    if (w.count[s] < 4) {
      fit->reason = "sparse";
      return 0;
    }
  }
  double single;
  const pair_t p = search(&w, &single);
  const double residual = fmax(energy - p.score, 1e-14 * energy);
  const double noise = residual / (fit->re_count - 2*rows);
  const double improvement = fmax(0.0, p.score - single) / noise;
  fit->gain_db = 10.0 * log10(fmax(improvement, 1e-12));
  fit->separation_samp = (p.late - p.first) * unit;
  if (p.p1 > 0 && p.p2 > 0) {
    fit->amplitude_ratio = sqrt(fmin(p.p1,p.p2)/fmax(p.p1,p.p2));
    fit->coherence = fmin(1.0, power(p.cross)/(p.p1*p.p2));
  }
  /* Conservative, dimensionless engineering gates, not a probability of
   * detection. Never replace a valid main peak merely because a second
   * component can fit part of the noise. */
  if (improvement < 25.0) fit->reason = "weak_gain";
  else if (p.late - p.first < 0.375) fit->reason = "unresolved";
  else if (p.first <= -radius || p.late >= radius) fit->reason = "edge";
  else if (fit->amplitude_ratio < 0.12) fit->reason = "weak_path";
  else if (fit->coherence < 0.60) fit->reason = "incoherent";
  else {
    fit->first_samp = main_samp + p.first * unit;
    fit->late_samp = main_samp + p.late * unit;
    fit->used = 1;
    fit->reason = "two_path";
  }
  return 0;
}
