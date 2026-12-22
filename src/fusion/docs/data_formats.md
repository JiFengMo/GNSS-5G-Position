# Data formats

## Complex IQ input

`bds-b1c-receiver` reads binary interleaved complex samples using the native
layout below:

```c
typedef struct {
  float i;
  float q;
} bds5g_cf32_t;
```

The sample rate and PRN are supplied on the command line. Frequency values use
Hz and time values use seconds or nanoseconds as indicated by each option.

## Common observation CSV

All positioning inputs use one row per satellite or NR anchor observation:

```text
timestamp_ns,source,source_id,source_x_m,source_y_m,source_z_m,pseudorange_m,sigma_m,cn0_db_hz,valid
```

Source identifiers:

| Value | System |
|---:|---|
| 0 | BeiDou B1C |
| 1 | NR SSB |
| 2 | NR PRS |

Coordinates are ECEF meters. `sigma_m` is the one-sigma measurement uncertainty
used by the WLS weight matrix. Invalid rows remain traceable in a file but are
excluded from the solution.

Provide one time-aligned epoch per solve. The caller maps event times onto
a common clock, applies any required propagation and clock corrections and
assigns the epoch time in nanoseconds to each aligned row. Preserve the
original event times separately. Assigning the same timestamp alone cannot
establish synchronization. The solver accepts B1C, SSB and PRS rows with a
true validity flag, finite source coordinates, finite positive range and
positive finite sigma. Among these rows a difference in `timestamp_ns`
rejects the entire solve with status -4. Geometric ranges shorter than
one metre are skipped at the current linearization point.

## Clock model and optional independent constraint

For one calibrated anchor, `--synchronized-nr` selects
`bds5g_fusion_solve_synchronized`. It requires distinct BDS satellites
and exactly one usable SSB or PRS range in the same epoch. The fourth
column is 1 for BDS and 0 for NR. No NR clock is estimated. The JSON
adds `"model": "synchronized_nr"` and the compatibility field
`nr_clock_bias_m` is fixed at zero. Do not combine this option with a
clock prior. The direct CLI rejects an invalid solve. For the upstream
clock, calibration and geometry checks and BDS fallback use the
[offline epoch processor](sync.md).

The default single-epoch model estimates a free bias for each system
present. A lone NR pseudorange with a free NR bias adds no position
information. For a mixed epoch with independent timing information one can
pass the following options as a pair to `bds5g-positioning`.

| Option | Meaning |
|---|---|
| `--nr-bias-prior-m M` | Signed mean of the remaining common NR bias in metres |
| `--nr-bias-sigma-m S` | Finite, strictly positive one-sigma uncertainty in metres |

The sign convention is measured pseudorange = geometric range + bias +
noise. The C API accepts a `bds5g_nr_bias_prior_t` via
`bds5g_fusion_solve_wls_with_prior`. A null pointer keeps the default model.
The prior refers to the absolute NR term left after upstream corrections.
An inter-system offset, a delay already removed from the measurement, or a
second use of the same observation would give a different statistical model.
Use the constraint only when its origin and validity for this epoch have
been independently established. Otherwise omit both options.

One Gaussian term on the common NR bias is applied once per iteration,
regardless of the number of NR rows. It contributes neither an observation
count nor a residual to the JSON diagnostics. A shared error between rows
requires separate handling upstream. The default Huber threshold on the
standardized range residuals is 3, and `--huber-sigma 0` selects plain WLS.
The prior retains its stated precision. Convergence requires both the
position step norm and each clock step magnitude to fall below the
configured tolerance (default 0.001 m).

## Position solution JSON

`bds5g-positioning` writes:

```json
{
  "ecef_m": [0.0, 0.0, 0.0],
  "bds_clock_bias_m": 0.0,
  "nr_clock_bias_m": 0.0,
  "residual_rms_m": 0.0,
  "used_observations": 0,
  "converged": true
}
```

`used_observations` counts measurements in the last position update.
`residual_rms_m` is the unweighted RMS of their residuals at the resulting
position, in metres. It does not measure error against a known position.

