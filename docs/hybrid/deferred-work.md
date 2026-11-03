# Deferred upstream follow-ups

## Incoming main calibration tooling

The following are inherited from main7749c28 and outside the merge-conflict resolution:

- The standalone calibration fitter can reach a singular Hessian for all-correct labels (for example one zero feature row with target one). The human-reviewed training pipeline does not call this fitter; it disables inherited calibration for newly trained categories. Add a single-class or damped-solver policy in a focused calibration change.
- Unit conversion in `standard_quantity` intentionally follows incoming main's four-decimal rounding; very small mil values can lose precision. Revisit precision/display policy separately rather than changing the merged unit contract here.
