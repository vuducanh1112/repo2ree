# Every number each .RData holds, the regenerated copy beside the authors': how many, how many differ, and
# by how much at most. An array with an est, ci.l and ci.u slice is compared slice by slice: the estimates
# are computed, the bounds drawn by Monte Carlo. The regenerated numbers go to results/values.tsv.
args <- commandArgs(trailingOnly = TRUE)
authors <- args[1]
numbers <- function(x) {
  if (is.environment(x) || is.function(x) || is.language(x)) return(numeric())
  if (is.list(x)) return(unlist(lapply(unclass(x), numbers), use.names = FALSE))
  if (is.numeric(x) || is.logical(x) || is.complex(x)) return(as.numeric(x))
  numeric()
}
slices <- function(x) {
  axis <- if (is.array(x)) which(vapply(dimnames(x), function(d) "est" %in% d, TRUE)) else integer()
  if (length(axis) != 1) return(list(all = numbers(x)))
  lapply(asplit(x, axis), as.numeric)
}
loaded <- function(file) {
  held <- new.env()
  load(file, envir = held)
  held
}
rows <- list()
values <- file("results/values.tsv", "w")
for (file in args[-1]) {
  theirs <- loaded(file.path(authors, basename(file)))
  ours <- loaded(file)
  for (name in sort(union(ls(theirs), ls(ours)))) {
    held <- exists(name, theirs, inherits = FALSE) && exists(name, ours, inherits = FALSE)
    a <- if (held) slices(get(name, theirs)) else list()
    b <- if (held) slices(get(name, ours)) else list()
    if (!held || !identical(names(a), names(b))) {
      rows[[length(rows) + 1]] <- data.frame(file = file, object = name, slice = NA, values = NA, differing = NA,
                                             max_abs_diff = NA, max_rel_diff = NA)
      next
    }
    for (slice in names(b)) {
      x <- a[[slice]]
      y <- b[[slice]]
      writeLines(paste(file, name, slice, format(y, digits = 15), sep = "\t"), values)
      if (length(x) != length(y)) {
        rows[[length(rows) + 1]] <- data.frame(file = file, object = name, slice = slice, values = NA,
                                               differing = NA, max_abs_diff = NA, max_rel_diff = NA)
        next
      }
      apart <- is.na(x) != is.na(y)
      both <- !is.na(x) & !is.na(y)
      abs_diff <- abs(x[both] - y[both])
      rel_diff <- ifelse(abs_diff == 0, 0, abs_diff / pmax(abs(x[both]), abs(y[both])))
      rows[[length(rows) + 1]] <- data.frame(
        file = file, object = name, slice = slice, values = length(y),
        differing = sum(apart) + sum(abs_diff != 0),
        max_abs_diff = if (any(apart)) Inf else signif(max(c(0, abs_diff)), 2),
        max_rel_diff = if (any(apart)) Inf else signif(max(c(0, rel_diff)), 2)
      )
    }
  }
}
close(values)
write.table(do.call(rbind, rows), "results/agreement.tsv", sep = "\t", quote = FALSE, row.names = FALSE)
