#!/usr/bin/env sh
set -eu

# The claim: the workflows write the ARC's tables, 303 of them, from the data it keeps in Git LFS, and all
# but 68 of those they write are the authors' own, byte for byte, or in the case of six of the seven DHARMa
# test tables, but for one column. The 68 differ from the authors' (R 4.5.3 on Windows, by the workflows'
# own notes) in digits the platform decides: the last of a double, or the sixth to eighth of a GLMM's fit, which
# its optimizer gives to within its tolerance, and two README texts name an assay folder as it was spelt
# before the ARC renamed it. They are pinned as this environment writes them.
#
# 21 of the tables the ARC holds no workflow writes: the supplement's Tables S1 to S3, which the ARC's README
# says were extracted from the submitted supplement, and eighteen figure tables of Manuscript_figures under
# names its script no longer gives them (Fig1A_..., where it now writes Fig1_A_...). The experiment deletes the
# tables first, so these read as deleted, and are named here.
#
# The DHARMa test tables are held without their outliers_p column: testOutliers(type = "bootstrap") draws
# without a seed (simulateResiduals seeds its own draws, then puts the session's random state back), so that
# column differs from run to run, here and in the authors' run alike.
DHARMA='*/DHARMa_tests_all_models.tsv'
# Pathspecs, quoted so the shell leaves their globs to git, which matches them across directories.
tables() { git diff "$@" -- 'runs/*.tsv' 'runs/*.txt' ":(exclude)runs/$DHARMA"; }

DELETED="runs/Manuscript_figures/Fig1A_physiology_plant_area_EMMs.tsv
runs/Manuscript_figures/Fig1B_physiology_leaf_temperature_EMMs.tsv
runs/Manuscript_figures/Fig1B_physiology_leaf_temperature_drought_effect.tsv
runs/Manuscript_figures/Fig1B_physiology_leaf_temperature_drought_effect_by_accession_Holm.tsv
runs/Manuscript_figures/Fig1C_physiology_gsw_EMMs.tsv
runs/Manuscript_figures/Fig1C_physiology_gsw_drought_effect.tsv
runs/Manuscript_figures/Fig2_drought_effects_pooled.tsv
runs/Manuscript_figures/Fig3AB_mucilage_EMMs_by_accession.tsv
runs/Manuscript_figures/Fig3AB_mucilage_drought_effect_by_accession.tsv
runs/Manuscript_figures/Fig3CD_mucilage_drought_effect_by_stem_class.tsv
runs/Manuscript_figures/Fig4A_composition_EMMs.tsv
runs/Manuscript_figures/Fig4A_fraction_difference_paired.tsv
runs/Manuscript_figures/Fig4B_drought_effect_pooled.tsv
runs/Manuscript_figures/Fig4CDE_drought_effect_by_accession_Holm.tsv
runs/Manuscript_figures/Fig5_germination_BC_drought_odds_ratios.tsv
runs/Manuscript_figures/Fig5_germination_BC_modelled_probabilities.tsv
runs/Manuscript_figures/Fig5_germination_D_PEG_minus0.6_drought_OR_by_accession_Holm.tsv
runs/Manuscript_figures/Fig5_germination_D_PEG_minus0.6_probabilities.tsv
runs/Manuscript_figures/Table_S1_statistical_tests.tsv
runs/Manuscript_figures/Table_S2_ANCOVA_covariates.tsv
runs/Manuscript_figures/Table_S3_associations_germination.tsv"
if [ "$(tables --name-only --diff-filter=D)" != "$DELETED" ]; then
  echo "the tables no workflow writes are not the 21 expected:" >&2
  tables --name-status --diff-filter=D >&2
  exit 1
fi
if [ -n "$(tables --name-only --diff-filter=ACRTUXB)" ]; then
  echo "the tables changed in other ways than in content:" >&2
  tables --name-status --diff-filter=ACRTUXB >&2
  exit 1
fi

MODIFIED=$(cat .ree/modified.sha256)
if [ "$(tables --name-only --diff-filter=M)" != "$(printf '%s\n' "$MODIFIED" | sed 's/^[0-9a-f]*  //')" ]; then
  echo "the tables that differ from the authors' are not the 68 expected:" >&2
  tables --name-status --diff-filter=M >&2
  exit 1
fi
printf '%s\n' "$MODIFIED" | sha256sum --check --strict --quiet

for table in $(git ls-files "runs/$DHARMA"); do
  written=$(cut -f1-4 "$table")
  case "$table" in
    runs/Fig5_germination/*) expected=e776b8427e1cfe98353fb4c37bda67fff3bda5aa2740f297aa44e8eb28afb24c; [ "$(printf '%s\n' "$written" | sha256sum | cut -d' ' -f1)" = "$expected" ] ;;
    *) [ "$written" = "$(git show "HEAD:$table" | cut -f1-4)" ] ;;
  esac || { echo "$table differs from what is expected of it, outliers_p aside" >&2; exit 1; }
done
echo "the runs hold: 68 tables as this environment writes them, the rest as the authors wrote them"
