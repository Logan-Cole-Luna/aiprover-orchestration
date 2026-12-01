# The programs the aiprover-orchestrator skill and the AIProver CLI call, as one profile. ./setup
# links it at aiprover/nix/tools, and the skill's env.sh puts its bin/ first on PATH, so a
# Claude Code session started outside the Nix shell uses exactly these. Lean is not here: elan
# installs the toolchain into ~/.elan, where the AIProver harness expects it.
{ pkgs }:
pkgs.buildEnv {
  name = "aiprover-orchestration-tools";
  paths = with pkgs; [
    # The skill's helpers, the trace pages (pygments), the reasoning proxy (aiohttp), and the
    # query server and pipeline (fastapi, uvicorn, anthropic, psutil). Investigations and research
    # sessions run their scripts with this interpreter, sandboxed, and compute with numpy, scipy
    # and sympy.
    (python312.withPackages (ps: [
      ps.pygments
      ps.aiohttp
      ps.fastapi
      ps.uvicorn
      ps.anthropic
      ps.psutil
      ps.numpy
      ps.scipy
      ps.sympy
    ]))
    # The `singular` command of agents with tools (aiprover_orchestration/cas): Groebner bases
    # and ideal membership certificates.
    singular
    # The `msolve` command (aiprover_orchestration/cas/msolve.py): Groebner bases over prime
    # fields and real root isolation over the rationals.
    msolve
    # Julia for the `homotopy` command (aiprover_orchestration/cas/homotopy.py), whose
    # HomotopyContinuation.jl lives in a depot that cas/homotopy_setup.jl prepares once per site
    # (HOMOTOPY_DEPOT), with the precompiled workload that lets a call start in seconds, which
    # julia.withPackages does not build.
    julia-bin
    # smsg, the solver of `sat-solve --graph` (aiprover_orchestration/sat/sat_solve.py).
    (import ./sms.nix { inherit pkgs; })
    jq
    ripgrep
    # npm: the server installs Codex when a user first needs it.
    nodejs
    # pdftoppm and pdftotext, with which Claude reads a project's PDF sources and the paper
    # service converts arXiv PDFs.
    poppler-utils
    git
    curl
    # No ssh: the system's own client is used, with the user's ~/.ssh/config, agent and
    # platform options (Ubuntu's permission rules, GSSAPI, macOS UseKeychain), which an
    # unpatched Nix OpenSSH rejects.
    # GNU userland on macOS as on Linux (readlink -f, date, sed, find -quit, bash 5 for the
    # setup scripts); flock guards the Lake workspace.
    bash
    coreutils
    findutils
    gnused
    flock
    # pdflatex with the packages of PREAMBLE in aiprover_orchestration/orchestrator/reports.
    (texliveSmall.withPackages (
      ps: with ps; [
        amsmath
        booktabs
        cleveref
        enumitem
        fancyvrb
        fvextra
        geometry
        hyperref
        inconsolata
        lineno
        lm
        mathtools
        microtype
        needspace
        tools
        upquote
        xcolor
        forloop
        courier
        times
        helvetic
      ]
    ))
  ];
}
