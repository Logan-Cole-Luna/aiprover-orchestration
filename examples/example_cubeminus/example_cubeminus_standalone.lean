import Mathlib
set_option autoImplicit false

theorem setting_factor (n : ℤ) : n ^ 3 - n = (n - 1) * n * (n + 1) := by
  ring

theorem setting_instance_two : (2 : ℤ) ^ 3 - 2 = 6 := by
  norm_num

theorem setting_instance_neg : (6 : ℤ) ∣ (-3) ^ 3 - (-3) := by
  decide



theorem two_dvd_consec (n : ℤ) : (2 : ℤ) ∣ (n - 1) * n * (n + 1) := by
  rcases Int.even_or_odd n with ⟨k, hk⟩ | ⟨k, hk⟩
  · subst hk
    exact ⟨(k + k - 1) * k * (k + k + 1), by ring⟩
  · subst hk
    exact ⟨k * (2 * k + 1) * (2 * k + 2), by ring⟩

theorem three_dvd_consec (n : ℤ) : (3 : ℤ) ∣ (n - 1) * n * (n + 1) := by
  have h : n % 3 = 0 ∨ n % 3 = 1 ∨ n % 3 = 2 := by omega
  rcases h with h | h | h
  · obtain ⟨k, hk⟩ : ∃ k, n = 3 * k := ⟨n / 3, by omega⟩
    subst hk
    exact ⟨(3 * k - 1) * k * (3 * k + 1), by ring⟩
  · obtain ⟨k, hk⟩ : ∃ k, n = 3 * k + 1 := ⟨n / 3, by omega⟩
    subst hk
    exact ⟨k * (3 * k + 1) * (3 * k + 2), by ring⟩
  · obtain ⟨k, hk⟩ : ∃ k, n = 3 * k + 2 := ⟨n / 3, by omega⟩
    subst hk
    exact ⟨(3 * k + 1) * (3 * k + 2) * (k + 1), by ring⟩

theorem solution (n : ℤ) : (6 : ℤ) ∣ n ^ 3 - n := by
  rw [setting_factor]
  have h2 := two_dvd_consec n
  have h3 := three_dvd_consec n
  have hc : IsCoprime (2 : ℤ) 3 := by
    rw [Int.isCoprime_iff_gcd_eq_one]; rfl
  have h := hc.mul_dvd h2 h3
  norm_num at h
  exact h
