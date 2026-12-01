# The Julia side of the `homotopy` command (homotopy.py), run under the sandbox:
#     julia homotopy.jl INPUT OUTPUT MODE SCRATCH_DEPOT SITE_DEPOT
# INPUT, written by homotopy.py, defines the variables `x`, the equations `F`
# and the inequations `G`. MODE is `solve`, `certify` or `decompose`. The
# result goes to OUTPUT as JSON. The site depot holds HomotopyContinuation and
# its compiled caches and is read only; the scratch depot takes what Julia
# writes.
input, output, mode, scratch, site = ARGS
empty!(DEPOT_PATH)
push!(DEPOT_PATH, scratch, site)
using HomotopyContinuation, LinearAlgebra
# The compiled calls of homotopy_setup.jl, where the site has them.
Base.find_package("HomotopyWorkload") === nothing || @eval using HomotopyWorkload

include(input)
system = System(F; variables = x)
# JSON has no infinity; Python reads these spellings of the values that are not finite.
number(v) = isnan(v) ? "NaN" : isinf(v) ? (v > 0 ? "Infinity" : "-Infinity") : string(Float64(v))
numbers(vs) = "[" * join(map(number, vs), ",") * "]"
complex(vs) = "[" * join(("[$(number(real(v))),$(number(imag(v)))]" for v in vs), ",") * "]"

function solved()
    result = solve(system; show_progress = false)
    paths = path_results(result)
    sides = isempty(G) ? nothing : System(G; variables = x)
    entries = String[]
    for path in paths
        is_success(path) || continue
        s = solution(path)
        values = sides === nothing ? Float64[] : abs.(sides(s))
        push!(entries, "{\"point\":$(complex(s)),\"residual\":$(number(norm(system(s), Inf))),\"condition\":$(number(path.condition_jacobian)),\"singular\":$(is_singular(path)),\"real\":$(is_real(path)),\"inequations\":$(numbers(values))}")
    end
    certified = ""
    if mode == "certify"
        try
            c = certify(system, result; show_progress = false)
            certified = ",\"certified\":{\"distinct\":$(ndistinct_certified(c)),\"real\":$(ndistinct_real_certified(c))}"
        catch error
            message = replace(sprint(showerror, error), r"[\"\\\n\$]" => " ")
            certified = ",\"certified\":{\"error\":\"$(first(message, 300))\"}"
        end
    end
    "{\"paths\":$(length(paths)),\"at_infinity\":$(count(is_at_infinity, paths)),\"failed\":$(count(is_failed, paths)),\"solutions\":[$(join(entries, ","))]$certified}"
end

function decomposed()
    N = numerical_irreducible_decomposition(system; show_progress = false)
    parts = ("{\"dimension\":$k,\"degrees\":[$(join(v, ","))]}" for (k, v) in sort(collect(degrees(N))))
    "{\"components\":[$(join(parts, ","))]}"
end

write(output, mode == "decompose" ? decomposed() : solved())
