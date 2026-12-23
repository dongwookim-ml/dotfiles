
# CLAUDE.md

Behavioral guidelines to merge with project-specific instructions.

## Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## Storage Policy on the ai2 Slurm Cluster

Applies when working on `ai2` (`gsai-login-2`). Ignore elsewhere. Paths changed on
2026-12-11; `/home1`, `/home`, `/scratch`, and `/public-dataset` no longer exist.

| Path | Purpose | Limit (space / files) |
|------|---------|-----------------------|
| `/login2-home/dongwookim` | `$HOME` on the login node. SSD. Shell, IDE, Claude Code, caches. Not visible to jobs. | 100GB / 1M |
| `/login2-data/dongwookim` | Code, conda envs, logs that jobs need. Mounted as `$HOME` on GPU nodes. | **500GB / 200k** |
| `/data-store1/dongwookim` | Datasets, models, checkpoints. | 1TB / 100k per TB (expandable) |
| `/shared-data` | Read-only shared datasets. | none |
| `/login-scratch` | Temporary downloads and staging. | Small, clean up immediately |
| `/local-data/user-data` | GPU node temp storage. Auto-deleted after the Slurm job ends. | ~0.5-7T |

1. Never store large data under the homes. Datasets, checkpoints, and models go in `/data-store1/dongwookim`.
2. Anything a Slurm job reads (code, envs, configs) must be under `/login2-data`, not the login SSD home.
3. Download external data to `/login-scratch` first, then move it. Delete from `/login-scratch` immediately after.
4. Minimize file count. File-count quotas are enforced from 2027-02-28. Bundle small files with `tar` and clear caches.
5. Warn the user if an operation risks exceeding a space or file-count limit. Check with `quota -s`.
6. GPU node temp data in `/local-data/user-data` is deleted after each Slurm job. Copy results out before the job ends.
7. IDE and AI tool directories stay as real directories in the login home: `~/.claude`, `~/.codex`, `~/.local`, `~/.vscode-server`, `~/.cursor-server`, and their installs, extensions, caches, and logs. Never symlink them to `/login2-data`. Admin notice, 2026-12-23. Jobs on GPU nodes see the separate `/login2-data` copies instead.
