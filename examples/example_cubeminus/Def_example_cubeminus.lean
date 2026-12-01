import Mathlib

theorem setting_factor (n : ℤ) : n ^ 3 - n = (n - 1) * n * (n + 1) := by
  ring

theorem setting_instance_two : (2 : ℤ) ^ 3 - 2 = 6 := by
  norm_num

theorem setting_instance_neg : (6 : ℤ) ∣ (-3) ^ 3 - (-3) := by
  decide
