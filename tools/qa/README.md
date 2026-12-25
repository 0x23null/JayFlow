# Static artifact evidence for native creative goal tests (#24)

The user's goal is a real desktop collaborator, not a browser-only demo.
LocalQA reported Blender absent and Roblox Studio RAM-constrained. Keep those
cases BLOCKED until the app is installed, resources suffice, and an approved
released build is available. Do not install software or access personal
projects. These developer/QA tools are independent of the JayFlow EXE.

For RBL1/RBL2, ask JayFlow the agreed natural goal in issue #24, not a list
of clicks. After it saves an authorized disposable **XML place** locally,
a tester may select that exact fixture and run this read-only inspection
using Python 3 already present on the QA computer:

```powershell
python tools/qa/inspect_rbxlx.py "<disposable QA folder>\place.rbxlx"
```

The JSON contains only static class/marker counts and booleans. No item
names, script source, credentials, paths, screenshots or artifacts are
reported. It does not execute scripts, load Roblox Studio, scan folders,
follow final-file symlinks or upload anything. It rejects binary .rbxl,
malformed/non-UTF-8 XML, DTD/entities and oversized/deep fixtures. A named
finish/checkpoint is only a candidate; a count is not proof of functionality.

Use the report alongside the actual independent observations below:

| Gate | Required independent observation |
|---|---|
| RBL1 structure | Blank local .rbxlx or .rbxl exists, opens in Studio, real spawn/anchored platforms/finish and coherent reachable route. |
| RBL1 playability | Play Solo with a fresh player, actually traverse route and reach finish; never publish. |
| RBL2 functionality | In a disposable copy, actually exercise checkpoint/respawn, timer and finish UI; save, reopen and repeat. |
| Visual quality | Observe actual editor and play preview, not a generated mock, and record concise evaluation. |
| Task ownership | Verify artifact came from JayFlow's high-level request during this run, not pre-created fixture. |

If the parser reports no finish candidate, inspect Studio; other naming
schemes exist. If any required observation is missing, mark PARTIAL,
FAIL or BLOCKED as appropriate, never PASS from the JSON alone.
No local QA artifact should be uploaded to the public repo. Include sanitized
counts, explicit acceptance outcomes and timing in issue #24. A tester may
perform these independent observations manually; do not feed them as steps
to the model.

Developer checks: `python -m unittest discover -s tools/qa -v`. These use
synthetic XML only; they do not prove native app operation.
