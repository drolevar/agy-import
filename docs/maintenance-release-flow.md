# From a new AGY CLI build to a helper release

When the detector finds a new stable AGY release, it queues the release tag and Linux archive SHA-256. Once that build reaches the front of the queue, GitHub Actions tests the storage adapter already on main. The job registers the candidate binary's exact identity in a disposable helper, then runs the native harness with synthetic conversations and a scripted localhost provider.

```mermaid
flowchart TD
    classDef ai fill:#eee5ff,stroke:#6941a5,color:#291445
    Detected["New stable AGY build detected"] --> Probe["Verify archive, binary and version. Test the existing adapter."]
    Probe -->|Pass| Generate["Generate the compatibility entries, next helper version and release notes. Open one PR."]
    Probe -->|Same adapter failure in two fresh profiles| Agent["AI · Copilot implements a change with the failure evidence"]:::ai
    Probe -->|Inconclusive| Retry["Retry preflight within its limit. Report an unresolved blocker."]
    Generate --> CI["Run required checks and certify the shipping helper"]
    Agent --> CI
    CI -->|Passed| Exact{"Does the entire PR tree match the patch regenerated from current main and its passing probe?"}
    Exact -->|Yes| Merge["Guarded squash merge of the verified head"]
    Exact -->|No| Review["AI · Copilot reviews the tested head"]:::ai
    Review -->|Approved| Merge
    Review -->|Actionable finding| Repair["AI · Repair the same PR within its attempt budget"]:::ai
    Repair --> CI
    CI -->|Failure| Failure{"Generated PR or infrastructure failure?"}
    Failure -->|Yes| Stop["Hold publication and report the evidence"]
    Failure -->|No, actionable code failure| Repair
    Merge --> Release["Certify the exact merge commit. Publish the helper and verify its assets."]
    Release --> Next["Admit the next queued build"]
```

A passing probe alone authorizes opening a PR. To ship without Copilot, the controller reproduces the complete Git tree from trusted main, the exact archive and binary digests, and the preflight run. A change to a single byte, file mode, or extra file invalidates the exemption. The controller checks the shipping candidate artifact and the tested base/head before merging, then verifies the resulting squash commit before reserving publication. Previously certified builds remain in the release.

The probe has two non-AI run reservations per base and fingerprint. Implementation and repairs share the existing three-attempt AI budget. A timeout, failed download, or missing evidence cannot authorize paid work. The ordinary operating guide covers activation, blocked tasks, and release recovery. [Automated maintenance](automated-maintenance.md)
