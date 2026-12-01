# Prepare a Julia depot for the `homotopy` command (homotopy.py), once per site:
#     julia homotopy_setup.jl DEPOT
# It installs HomotopyContinuation into the depot's default environment, with a
# small package, HomotopyWorkload, whose precompilation runs the calls of
# homotopy.jl on small systems. Julia then caches their native code, and a call
# of the command starts in seconds instead of compiling for minutes. Point
# HOMOTOPY_DEPOT at DEPOT afterwards.
depot = abspath(ARGS[1])
empty!(DEPOT_PATH)
push!(DEPOT_PATH, depot)
using Pkg
Pkg.activate()  # the depot's default environment
Pkg.add(["HomotopyContinuation", "PrecompileTools"])
workload = joinpath(depot, "dev", "HomotopyWorkload")
mkpath(joinpath(workload, "src"))
write(joinpath(workload, "Project.toml"), """
name = "HomotopyWorkload"
uuid = "8b5c2a3e-4f0d-4c71-9a55-2f3d6c1e7b90"
version = "0.1.0"

[deps]
HomotopyContinuation = "f213a82b-91d6-5c5d-acf7-10f1c761b327"
LinearAlgebra = "37e2e46d-f89d-539d-b4ee-838fcccc9c8e"
PrecompileTools = "aea7be01-6a6a-4083-8856-8a6e6704d82a"
""")
write(joinpath(workload, "src", "HomotopyWorkload.jl"), """
module HomotopyWorkload
using HomotopyContinuation, LinearAlgebra, PrecompileTools
@compile_workload begin
    @var x[1:2]
    F = Expression[x[1]^2 + x[2]^2 - 1, (3//2) * x[1]^3 - x[2]]
    system = System(F; variables = x)
    result = solve(system; show_progress = false)
    for path in path_results(result)
        s = solution(path)
        norm(system(s), Inf), path.condition_jacobian, is_singular(path), is_real(path)
        is_success(path), is_at_infinity(path), is_failed(path)
        abs.(System(Expression[x[1]]; variables = x)(s))
    end
    certified = certify(system, result; show_progress = false)
    ndistinct_certified(certified), ndistinct_real_certified(certified)
    solve(System([F; x[1] - x[2]]; variables = x); show_progress = false)
    degrees(numerical_irreducible_decomposition(System(F[1:1]; variables = x); show_progress = false))
    @var y[1:3]
    G = Expression[sum(y .^ 2) - 1, y[1] * y[2] * y[3]]
    degrees(numerical_irreducible_decomposition(System(G; variables = y); show_progress = false))
    solve(System([G; y[1] - y[2]; y[2] + 2y[3]]; variables = y); show_progress = false)
end
end
""")
Pkg.develop(path = workload)
Pkg.precompile()
