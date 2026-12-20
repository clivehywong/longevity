#!/usr/bin/env Rscript
# Generic one-map pTFCE runner (analytic / parametric GRF).
#
# Usage:
#   Rscript run_ptfce_map.R <z.nii.gz> <mask.nii.gz> <outdir> <V> <Rd> <resels>
#
# The Z map must be ONE-SIDED (a named contrast direction). A two-sided map is
# never produced here: run the opposite direction as a separate sign-flipped
# map and record the flip in the caller metadata.
#
# Inputs:
#   z.nii.gz   3-D one-sided Z map, finite everywhere inside the mask
#   mask.nii.gz  3-D mask on the same grid; the pTFCE mask
#   V, Rd, resels  FSL smoothest parameters (VOLUME, DLH*VOLUME, RESELS)
#
# Outputs (inside <outdir>):
#   enhanced_z.nii.gz   pTFCE-enhanced Z
#   enhanced_p.nii.gz   pTFCE-enhanced p
#   summary.tsv         key/value summary including the package versions
#
# The script refuses to emit final output when pTFCE produced any NaN inside
# the mask. Set ALLOW_NAN=1 only for diagnostic benchmarking.
#
# pTFCE is pinned to 0.2.2.1; the pin is enforced below.

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 6) {
  stop("usage: run_ptfce_map.R z.nii.gz mask.nii.gz outdir V Rd resels")
}
options(warn = 1)

PINNED_PTFCE <- "0.2.2.1"

suppressPackageStartupMessages({
  library(pTFCE)
  library(oro.nifti)
  library(mmand)
})

installed <- as.character(packageVersion("pTFCE"))
if (installed != PINNED_PTFCE) {
  stop(sprintf(
    "pTFCE version mismatch: this script is pinned to %s but %s is installed",
    PINNED_PTFCE, installed))
}

z_path <- args[1]
mask_path <- args[2]
outdir <- args[3]
V <- as.numeric(args[4])
Rd <- as.numeric(args[5])
resels <- as.numeric(args[6])

if (!is.finite(V) || V <= 0) stop("V must be a finite positive number")
if (!is.finite(Rd) || Rd <= 0) stop("Rd must be a finite positive number")
if (!is.finite(resels) || resels <= 0) stop("resels must be a finite positive number")

z <- readNIfTI(z_path)
mask <- readNIfTI(mask_path)
if (!identical(dim(z)[1:3], dim(mask)[1:3])) {
  stop("z map and mask are not on the same grid")
}
inside <- mask > 0.5
if (!any(inside)) stop("mask is empty")
if (any(!is.finite(z[inside]))) {
  stop("z map contains non-finite values inside the mask; refusing to run")
}

dir.create(outdir, recursive = TRUE, showWarnings = FALSE)

elapsed <- system.time({
  result <- ptfce(z, mask, V = V, Rd = Rd, resels = resels, verbose = FALSE)
})[["elapsed"]]

writeNIfTI(result$Z, file.path(outdir, "enhanced_z"))
writeNIfTI(result$p, file.path(outdir, "enhanced_p"))

n_nan <- sum(is.nan(result$Z[inside]))
summary <- data.frame(
  key = c("elapsed_seconds", "number_of_resels", "fwer0.05_Z", "max_enhanced_Z",
          "n_significant", "n_nan_inside_mask", "ptfce_version", "r_version",
          "oro_nifti_version", "mmand_version", "omp_threads", "status"),
  value = c(elapsed, result$number_of_resels, result$fwer0.05.Z,
            max(result$Z[inside], na.rm = TRUE),
            sum(result$Z >= result$fwer0.05.Z & inside, na.rm = TRUE), n_nan,
            installed, R.version.string,
            as.character(packageVersion("oro.nifti")),
            as.character(packageVersion("mmand")),
            Sys.getenv("OMP_NUM_THREADS", "1"),
            ifelse(n_nan == 0, "ok", "nan_error"))
)
write.table(summary, file.path(outdir, "summary.tsv"), sep = "\t",
            row.names = FALSE, quote = FALSE)
print(summary)

if (n_nan > 0 && Sys.getenv("ALLOW_NAN", "0") != "1") {
  stop(sprintf("pTFCE produced %d NaNs inside the mask; refusing final output", n_nan))
}
