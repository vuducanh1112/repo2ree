#!/usr/bin/env sh
set -eu

# Every stage of the capsule from its observed data: the first stage's city-specific fits, the second stage's
# meta-analysis, the modeled suicide counts, then the projection. The capsule's code/run.sh, its Reproducible
# Run, leaves all but the projection commented out, and projects from the results of the first three stages the
# capsule holds. Each stage writes its results over the authors' copies in data/output and data/modeled, so
# those are kept aside first, and every number they hold is set beside the one this run writes, in
# results/agreement.tsv.
STAGES="data/output/1st_coef_vcov.RData data/output/mvoverall.RData data/output/mypred.RData
data/output/metavariable.RData data/output/blupres.RData data/output/New_blups.RData
data/modeled/modeled_suicide.RData data/output/ANAF.RData data/output/ANAF_city.RData"
AUTHORS=$(mktemp -d)
# shellcheck disable=SC2086
cp $STAGES "$AUTHORS/"

Rscript /code/Setting.R
# The first two stages draw on whatever device is open, which Code Ocean's RStudio gives them room on and a
# script run does not: R's default device of 7 inches has no room for the margins of their grids of plots, and
# each stage stops once it has saved its results. The first stage plots its 24 fits per page on the device its
# pdf() call, commented out, would open; the second its Figure S3, 30 countries, on none of its own, and here
# on a page of 12 by 14 inches. The devices are opened before the scripts run, unchanged.
Rscript -e 'pdf("/results/1st_stage_overall.pdf", width = 9, height = 13); source("/code/1.FirstStage.R")'
Rscript -e 'pdf("/results/FigureS3.pdf", width = 12, height = 14); source("/code/2.SecondStage.R")'
Rscript /code/3.ModeledSuicide.R
Rscript /code/4.ProjectionANAF.R

# shellcheck disable=SC2086
R --vanilla -s -f .ree/compare_stages.R --args "$AUTHORS" $STAGES
