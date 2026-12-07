# Release process (FR-10.09)

Publication requires explicit maintainer approval. The release script
enforces this with an environment gate and a green beta validation;
there is no auto-publish workflow in the repository.

## Steps

1. **Confirm the tree is clean.** The script refuses to tag with
   uncommitted changes, so `HEAD` is exactly what ships.
2. **Run the release script:**

   ```sh
   MENDICANT_RELEASE_APPROVED=1 RELEASE_VERSION=v0.1.0-beta.1 \
       python3 scripts/release/release.py
   ```

   The script, in order:
   - refuses on a dirty tree or if `HEAD` already carries a tag,
   - runs `scripts/validate_beta.py` (clean install from a freshly
     built wheel plus the security and evidence-integrity acceptance
     suites) and refuses on any failure or skip,
   - refuses without `MENDICANT_RELEASE_APPROVED=1`,
   - requires `docs/mendicant/changelog.md` to exist,
   - creates an annotated tag,
   - builds the release bundle from the tagged tree and writes
     `dist/` with wheel, sdist, `SHA256SUMS.txt`, and
     `provenance.json` (commit, tag, dependency lock hash, builder,
     platform, artifact checksums).

3. **Publish manually.** Attaching the changelog, migration notes
   (`changelog.md`, Migration notes), rollback guidance
   (`changelog.md`, Rollback guidance), `SHA256SUMS.txt`, and
   `provenance.json` to the release notes is a human step. Nothing
   uploads itself.

## Changelog policy

Every release entry covers: what changed, migration notes referencing
the alembic revisions it ships, and rollback guidance. The changelog
lives at `docs/mendicant/changelog.md` and is validated by the
release script's existence check.

## Approval semantics

`MENDICANT_RELEASE_APPROVED=1` is the explicit maintainer approval
record for a run. Approval is per-invocation: the variable must be
present every time. A maintainer who has not reviewed the diff, the
scorecard (`docs/mendicant/scorecard.md`), the supply-chain review
(`docs/mendicant/supply-chain.md`), and the beta validation results
(`docs/mendicant/beta-validation.md`) should not set it.
