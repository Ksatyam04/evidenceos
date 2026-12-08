# Evaluation registry

Apply the versioned migrations with `python -m scripts.project migrate` and run the local API, frontend and ingestion worker.

## Import the Rivermark candidates

1. As an owner or editor, upload [station-v1.md](../data/fixtures/evaluation/station-v1.md) with version label `v1`. Upload [station-v2.md](../data/fixtures/evaluation/station-v2.md) as version `v2` of the same document. Both are original fictional manuals. Wait for both versions to become ready.
2. Save the two authenticated JSON responses from `GET /api/v1/tenants/{tenant_id}/versions/{version_id}/source` into the project's private `.cache` directory. The document source opens in the browser and its source request is available in the browser's Network panel.
3. Resolve the candidate version labels and section headings to the IDs returned by ingestion. Substitute the collection UUID and use the responses from the matching versions.

   ```powershell
   python -m scripts.evaluation_candidates COLLECTION_UUID .cache/source-v1.json .cache/source-v2.json
   ```

4. Paste the printed JSON into **Evaluation Registry**, under **Import evaluation draft**. The registry starts with 60 candidates and zero approvals. The proposed split is 40 development and 20 final. The API can also register the same payload using the session, mutation CSRF token and an idempotency key.

## Review and freeze

Choose a draft question and inspect the proposed claims, answerability and supporting passages against the scoped source versions. Each supporting passage links to its exact location in the source reader. Use **Read full version** to inspect surrounding context or check an abstention. Report related wording with the same family ID or copy the approved item ID shown on the related draft question. Record an approval or rejection using the confirmation checkbox. A successful edit increments the revision and clears the effective approval. The registry retains the exact reviewed content in private, append-only review events. Each alias references the approval event it relied on, which remains traceable if the related question is revised. Via the API, edits require the quoted `item_sha256` in `If-Match`, and reviews attest to that digest in their request body. Review retries still require a current revision, an accessible source and a draft suite.

An owner can freeze after all current revisions are approved and the split meets the rules. Ordinary gold uses 40 development and 20 final items. Advanced gold uses 80 development, 20 historical items with recorded final exposure and 20 new final items. The separate adversarial allocation is 30 reviewed cases. Duplicate normalized questions or a canonical family spanning splits block freeze. The freeze action requires the exact preview digest and an exposure declaration. Record any reviewer/selector overlap in the notes. Known or uncertain exposure requires notes.

The server keeps canonical identities per tenant using normalized family names, normalized question fingerprints and explicit reviewer aliases. Exact matches survive a suite clone or reimport. Reviewers decide semantic paraphrase overlap and report unresolved or external exposure. A proposed split in the checked-in candidate file provides neither concealment nor evidence of freshness. Anyone who has used the final candidates for selection or analysis must disclose it before any final claim.

After freeze, the registry shows the dataset digest, split counts and accessible development or adversarial items. Final and historical text and labels are absent from ordinary responses for every role. E10 exposes no run or unseal endpoint. A later execution stage must lock the configuration, check exposure and reserve the final groups once. Fixture attestations in isolated tests exercise the workflow and never change the actual candidates' review status.

Migration 0008 preserves pre-registry rows. Invalid legacy items are excluded from item responses and cannot be approved or frozen. Register a new draft with version-scoped labels to carry forward that material.
