---
name: test-submission-runtime
description: Exercise an ELT submission under the operator's calling convention when creating or revising its entry point, paths, imports or output files.
---

Use the public services document's candidate_env for task inputs. The operator installs code in the persistent workspace and invokes the entry point there. Derive the warehouse location from the working directory unless the task specifies another location. Session variables such as ELT_CODE_DIR and ELT_WORKSPACE help author the submission. A pipeline that indexes those variables or TMPDIR can fail in the operator process. Place writable run files under the workspace. Keep test databases, downloads, and virtual environments outside the submitted code tree.

The pinned DuckDB image provides Bash, Python's standard library and DuckDB. Read machine-readable contracts using the available format and libraries. A successful import on the authoring host proves little about what will import in the image.

Prepare a disposable directory below TMPDIR containing the actual entry point and code in their installed layout. Link its contracts directory to the public contract bundle when required. Use a small representative fixture if a full historical rebuild is impractical. Run the provided local probe with the working directory you prepared:

    python3 "$ELT_RUNTIME_PROBE" "$test_workspace" run

Resolve the first execution error and repeat. For a successful run, open the closed warehouse read-only, check one expected row and exercise a replay when relevant. Finish by cleaning up the disposable files you created. The probe approximates the image's environment and Python imports on the SDK host. Record its result as a local test; Docker execution happens at submission.
