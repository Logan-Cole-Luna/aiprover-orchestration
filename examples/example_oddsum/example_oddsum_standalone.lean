import Mathlib
set_option autoImplicit false

theorem setting_zero : ∑ i ∈ Finset.range 0, (2 * i + 1) = 0 ^ 2 := by
  simp

theorem setting_three : ∑ i ∈ Finset.range 3, (2 * i + 1) = 3 ^ 2 := by
  decide

theorem setting_step (n : ℕ) :
    ∑ i ∈ Finset.range (n + 1), (2 * i + 1) = ∑ i ∈ Finset.range n, (2 * i + 1) + (2 * n + 1) := by
  rw [Finset.sum_range_succ]



theorem odd_sum_step_alg (n : ℕ) : n ^ 2 + (2 * n + 1) = (n + 1) ^ 2 := by
  ring

theorem solution (n : ℕ) : ∑ i ∈ Finset.range n, (2 * i + 1) = n ^ 2 := by
  induction n with
    | zero => simp
    | succ k ih => rw [Finset.sum_range_succ, ih, odd_sum_step_alg]
