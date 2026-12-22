#!/usr/bin/env Rscript
# Synthetic cross-check of the pinned pTFCE scalar helpers.
#
# Usage:
#   Rscript ptfce_fwe_crosscheck.R <cases.tsv> <out.tsv> <provenance.txt> <sources.txt>
#
# <cases.tsv>  tab separated, header row, columns:
#     case_id      character
#     kind         "p2z" | "z2p"
#     resel_count  numeric (written by the driver with 17 significant digits)
#     value        numeric (a FWER level for "p2z", a Z for "z2p")
#     expected     character (recorded for provenance; NOT used by R)
#     note         character (recorded for provenance; NOT used by R)
#
# <out.tsv>        one row per case: the value the *pinned package* returned.
# <provenance.txt> key=value lines: R version, package versions, library paths
#                  and the value the pinned formula reaches at Z = 2.
# <sources.txt>    the deparsed bodies of pTFCE::fwe.p2z / pTFCE::fwe.z2p, so
#                  the recorded numbers can be read against the exact code
#                  that produced them.
#
# Scope: this script calls **only** the two exported scalar helpers of the
# installed pTFCE package.  It reads no image, no map, no mask, no subject
# data, it runs no `ptfce()`, no `smoothest()` and no `randomise`, and it
# performs no inference.  It never writes into a derivatives tree.
#
# Library provenance: the driver clears R_LIBS and R_LIBS_SITE (they are
# prepended to .libPaths() and could shadow the configured durable library) and
# keeps only R_LIBS_USER.  <provenance.txt> records find.package("pTFCE"), the
# loaded namespace path, the actual .libPaths() and R's own startup view of
# R_LIBS / R_LIBS_SITE / R_LIBS_USER, so the evidence shows which installation
# produced the numbers.
#
# Nothing here modifies the package result: `r_target` merely mirrors the first
# line of the pinned fwe.p2z body (recorded in <sources.txt>) so the driver can
# report the target each side actually solved for.

options(warn = 1)

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 4) {
  stop("usage: ptfce_fwe_crosscheck.R cases.tsv out.tsv provenance.txt sources.txt")
}
cases_path <- args[1]
out_path <- args[2]
provenance_path <- args[3]
sources_path <- args[4]

suppressPackageStartupMessages({
  library(pTFCE)
})

fmt <- function(x) {
  if (length(x) != 1) return("NA")
  if (is.nan(x)) return("NaN")
  if (is.na(x)) return("NA")
  sprintf("%.17g", x)
}

raw <- readLines(cases_path, warn = FALSE)
raw <- raw[nzchar(raw)]
if (length(raw) < 2) stop("cases file has no data rows")
header <- strsplit(raw[1], "\t", fixed = TRUE)[[1]]
required <- c("case_id", "kind", "resel_count", "value")
absent <- setdiff(required, header)
if (length(absent)) {
  stop(sprintf("cases file is missing column(s): %s", paste(absent, collapse = ", ")))
}
idx <- match(required, header)
if (anyNA(idx)) {
  stop("cases file header does not contain every required column")
}
names(idx) <- required

rows <- raw[-1]
out_lines <- c(
  paste(c("case_id", "kind", "resel_count", "value", "r_target",
          "r_status", "r_result", "r_message"), collapse = "\t")
)

for (row in rows) {
  fields <- strsplit(row, "\t", fixed = TRUE)[[1]]
  if (length(fields) < length(header)) {
    stop(sprintf("malformed case row: %s", row))
  }
  case_id <- fields[idx[["case_id"]]]
  kind <- fields[idx[["kind"]]]
  resel_count <- as.numeric(fields[idx[["resel_count"]]])
  value <- as.numeric(fields[idx[["value"]]])
  if (is.na(resel_count) && !is.nan(resel_count)) {
    stop(sprintf("case %s: resel_count is not numeric", case_id))
  }

  # Mirrors the first line of the pinned fwe.p2z body; used for reporting only.
  r_target <- if (identical(kind, "p2z")) value / (resel_count * 0.11694) else NA_real_

  result <- tryCatch(
    {
      value_out <- if (identical(kind, "p2z")) {
        pTFCE::fwe.p2z(resel_count, value)
      } else if (identical(kind, "z2p")) {
        pTFCE::fwe.z2p(resel_count, value)
      } else {
        stop(sprintf("unknown case kind %s", kind))
      }
      list(status = "ok", value = value_out, message = "")
    },
    error = function(e) {
      list(status = "error", value = NA_real_, message = conditionMessage(e))
    }
  )

  message_text <- gsub("[\t\r\n]", " ", result$message)
  out_lines <- c(
    out_lines,
    paste(
      c(case_id, kind, fmt(resel_count), fmt(value), fmt(r_target),
        result$status, fmt(result$value), message_text),
      collapse = "\t"
    )
  )
}

writeLines(out_lines, out_path)

pkg_version <- function(name) {
  tryCatch(as.character(utils::packageVersion(name)), error = function(e) "not installed")
}

find_package_path <- function(name) {
  tryCatch(find.package(name), error = function(e) "not found")
}

namespace_path <- function(name) {
  tryCatch(
    getNamespaceInfo(asNamespace(name), "path"),
    error = function(e) "not loaded"
  )
}

env_or_empty <- function(name) {
  value <- Sys.getenv(name, unset = "")
  if (nzchar(value)) value else "<unset>"
}

provenance <- c(
  paste0("r_version_string=", R.version.string),
  paste0("r_version=", paste(R.version$major, R.version$minor, sep = ".")),
  paste0("r_platform=", R.version$platform),
  paste0("ptfce_version=", pkg_version("pTFCE")),
  paste0("oro_nifti_version=", pkg_version("oro.nifti")),
  paste0("mmand_version=", pkg_version("mmand")),
  paste0("methods_version=", pkg_version("methods")),
  # Actual search path of this process, and the installation each package was
  # really resolved from.  These prove which library produced the numbers.
  paste0("lib_paths=", paste(.libPaths(), collapse = ";")),
  paste0("find_package_ptfce=", find_package_path("pTFCE")),
  paste0("find_package_oro_nifti=", find_package_path("oro.nifti")),
  paste0("find_package_mmand=", find_package_path("mmand")),
  paste0("ptfce_namespace_path=", namespace_path("pTFCE")),
  # R's own startup view of the library variables.  R repopulates R_LIBS_SITE
  # from its Renviron defaults, so these values are provenance, not proof that
  # nothing was inherited: the driver-side record of the child environment is
  # what proves R_LIBS / R_LIBS_SITE were cleared before R started.
  paste0("r_libs=", env_or_empty("R_LIBS")),
  paste0("r_libs_site=", env_or_empty("R_LIBS_SITE")),
  paste0("r_libs_user=", Sys.getenv("R_LIBS_USER")),
  paste0("n_cases=", length(rows)),
  # The value the pinned formula reaches at the bottom of its own Z >= 2 domain.
  # Written with 17 significant digits, which round-trips a binary64 exactly.
  paste0("boundary_z2=", fmt(exp(-0.5 * 2 * 2) * (2 * 2 - 1)))
)
writeLines(provenance, provenance_path)

sources <- c(
  "---- pTFCE::fwe.p2z ----",
  deparse(pTFCE::fwe.p2z),
  "---- pTFCE::fwe.z2p ----",
  deparse(pTFCE::fwe.z2p)
)
writeLines(sources, sources_path)
