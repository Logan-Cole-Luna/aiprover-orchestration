import Lake
open Lake DSL

-- Lean v4.35.0 with Mathlib v4.35.0, whose packages are those of the Lean
-- project that setup builds (.lake/packages is a link to them).
package «orchestration» where
  leanOptions := #[⟨`autoImplicit, false⟩]
  -- `limits.MAX_LEAN_MB`: the bound of builds, which AIPROVER_LEAN_MB does
  -- not change; `lake env lean` takes `limits.lean_megabytes()`.
  weakLeanArgs := #["-M8192"]

require mathlib from git
  "https://github.com/leanprover-community/mathlib4" @ "v4.35.0"

require REPL from git
  "https://github.com/leanprover-community/repl.git" @ "v4.35.0"

require cslib from git
  "https://github.com/leanprover/cslib" @ "v4.35.0"

lean_lib «Definitions» where
lean_lib «Theorems» where
@[default_target]
lean_lib «Solutions» where
