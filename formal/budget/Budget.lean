import Std

namespace Budget

/-- `Sum` compares totals. `RSS` compares sums of squares, so no rounded root decides a verdict. -/
inductive Rule where
  | sum | rss
  deriving DecidableEq, Repr

def cost : Rule → Nat → Nat
  | .sum, v => v
  | .rss, v => v * v

def total (r : Rule) : List Nat → Nat
  | [] => 0
  | v :: vs => cost r v + total r vs

/-- The verdict that every report must agree with. -/
def Fits (r : Rule) (limit : Nat) (vs : List Nat) : Prop := total r vs ≤ cost r limit

instance (r : Rule) (limit : Nat) (vs : List Nat) : Decidable (Fits r limit vs) :=
  inferInstanceAs (Decidable (_ ≤ _))

theorem cost_mono (r : Rule) {a b : Nat} (h : a ≤ b) : cost r a ≤ cost r b := by
  cases r
  · exact h
  · exact Nat.mul_le_mul h h

/-! ### Integer square root and displayed totals -/

def root (n : Nat) : Nat :=
  if n = 0 then 0
  else
    let r := 2 * root (n / 4)
    if (r + 1) * (r + 1) ≤ n then r + 1 else r
termination_by n
decreasing_by omega

theorem root_spec (n : Nat) : root n * root n ≤ n ∧ n < (root n + 1) * (root n + 1) := by
  induction n using Nat.strongRecOn with
  | _ n ih =>
    unfold root
    split
    next zero => subst zero; decide
    next pos =>
      have ⟨lo, hi⟩ := ih (n / 4) (by omega)
      generalize root (n / 4) = q at lo hi
      have low : 2 * q * (2 * q) = 4 * (q * q) := by
        rw [Nat.mul_mul_mul_comm]
      have high : (2 * q + 1 + 1) * (2 * q + 1 + 1) = 4 * ((q + 1) * (q + 1)) := by
        rw [show 2 * q + 1 + 1 = 2 * (q + 1) by omega, Nat.mul_mul_mul_comm]
      simp only
      split
      next up => exact ⟨up, by omega⟩
      next down => exact ⟨by omega, by omega⟩

theorem lt_of_sq {a b : Nat} (h : a * a < b * b) : a < b := by
  apply Decidable.byContradiction
  intro no
  exact absurd (Nat.lt_of_lt_of_le h (Nat.mul_le_mul (Nat.le_of_not_lt no) (Nat.le_of_not_lt no))) (Nat.lt_irrefl _)

theorem le_of_sq {a b : Nat} (h : a * a ≤ b * b) : a ≤ b :=
  Nat.le_of_lt_succ (lt_of_sq (Nat.lt_of_le_of_lt h
    (Nat.lt_of_lt_of_le (Nat.lt_succ_self _) (by rw [Nat.succ_mul, Nat.mul_succ]; omega))))

/-- The root is the largest value whose square is within the room. -/
theorem le_root (v n : Nat) : v ≤ root n ↔ v * v ≤ n := by
  have ⟨lo, hi⟩ := root_spec n
  constructor
  · intro h; exact Nat.le_trans (Nat.mul_le_mul h h) lo
  · intro h; exact Nat.le_of_lt_succ (lt_of_sq (Nat.lt_of_le_of_lt h hi))

def used : Rule → List Nat → Nat
  | .sum, vs => total .sum vs
  | .rss, vs =>
    let s := total .rss vs
    if root s * root s = s then root s else root s + 1

/-- Rounding up the displayed usage never changes the exact verdict. -/
theorem used_verdict (r : Rule) (limit : Nat) (vs : List Nat) : used r vs ≤ limit ↔ Fits r limit vs := by
  cases r
  · exact Iff.rfl
  · simp only [used, Fits, cost]
    generalize total .rss vs = s
    have ⟨lo, hi⟩ := root_spec s
    split
    next exact_ =>
      constructor
      · intro h; rw [← exact_]; exact Nat.mul_le_mul h h
      · intro h; rw [← exact_] at h; exact le_of_sq h
    next inexact =>
      constructor
      · intro h; exact Nat.le_of_lt (Nat.lt_of_lt_of_le hi (Nat.mul_le_mul h h))
      · intro h
        apply Decidable.byContradiction
        intro no
        have : limit ≤ root s := by omega
        exact inexact (Nat.le_antisymm lo (Nat.le_trans h (Nat.mul_le_mul this this)))

/-- Rounding a quantity up to a coarser unit neither hides nor invents an excess. -/
theorem ceil_verdict (a d limit : Nat) (pos : 0 < d) : (a + d - 1) / d ≤ limit ↔ a ≤ limit * d := by
  rw [← Nat.lt_succ_iff, Nat.div_lt_iff_lt_mul pos, Nat.succ_mul]
  omega

/-- A margin in ppm rounds down, so it is negative exactly when the constraint fails. -/
theorem ppm_sign (margin limit : Int) (pos : 0 < limit) : margin * 1000000 / limit < 0 ↔ margin < 0 := by
  rw [Int.ediv_lt_iff_lt_mul pos]
  omega

/-! ### From block passes to the chip -/

def Within : List Nat → List Nat → Prop
  | [], [] => True
  | m :: ms, a :: as => m ≤ a ∧ Within ms as
  | _, _ => False

/-- Blocks inside their allocations need no further check when the allocations fit. -/
theorem blocks_compose (r : Rule) (limit : Nat) : (measured allocated : List Nat) →
    Within measured allocated → Fits r limit allocated → Fits r limit measured := by
  intro ms as local_ fit
  refine Nat.le_trans ?_ fit
  clear fit
  induction ms generalizing as with
  | nil => exact Nat.zero_le _
  | cons m ms ih =>
    cases as with
    | nil => exact local_.elim
    | cons a as => exact Nat.add_le_add (cost_mono r local_.1) (ih as local_.2)

/-! ### Level 1 transfer -/

/-- What `_transfer` leaves with the donor on one axis, beside all other proposed allocations. -/
def leave (r : Rule) (limit : Nat) (others : List Nat) (own measured : Nat) : Option Nat :=
  if Fits r limit others then
    let room := cost r limit - total r others
    let v := min own (match r with | .sum => room | .rss => root room)
    if v < measured then none else some v
  else none

theorem available (r : Rule) (v room : Nat) :
    v ≤ (match r with | .sum => room | .rss => root room) ↔ cost r v ≤ room := by
  cases r
  · exact Iff.rfl
  · exact le_root v room

/-- The donor keeps its measured use and the largest integer allocation that conserves the limit. -/
theorem leave_best {r limit others own measured v} (h : leave r limit others own measured = some v) :
    measured ≤ v ∧ v ≤ own ∧ Fits r limit (v :: others) ∧
      ∀ w, w ≤ own → Fits r limit (w :: others) → w ≤ v := by
  unfold leave at h
  split at h
  next rest =>
    simp only at h
    split at h
    · cases h
    next enough =>
      cases h
      simp only [Fits, total] at rest ⊢
      have fits := (available r (min own _) (cost r limit - total r others)).1 (Nat.min_le_right ..)
      refine ⟨Nat.le_of_not_lt enough, Nat.min_le_left .., by omega, fun w own_ fit => ?_⟩
      exact Nat.le_min.2 ⟨own_, (available r w _).2 (by omega)⟩
  · cases h

/-- A refusal is never an artifact of rounding. No allocation at all would have worked. -/
theorem leave_none {r limit others own measured} (h : leave r limit others own measured = none) (v : Nat)
    (enough : measured ≤ v) (own_ : v ≤ own) : ¬ Fits r limit (v :: others) := by
  intro fit
  simp only [Fits, total] at fit
  have rest : Fits r limit others := by simp only [Fits]; omega
  simp only [leave, rest, if_true] at h
  split at h
  next short =>
    have := Nat.le_min.2 ⟨own_, (available r v (cost r limit - total r others)).2 (by omega)⟩
    omega
  · cases h

/-! ### The whole plan and chains of transfers -/

inductive Axis where
  | area | current | power | noise
  deriving DecidableEq, Repr

def axes : List Axis := [.area, .current, .power, .noise]

theorem all_axes (a : Axis) : a ∈ axes := by cases a <;> decide

def rule : Axis → Rule
  | .noise => .rss
  | _ => .sum

abbrev Vector4 := Axis → Nat

/-- Blocks are numbered from zero. The limits never change, so they are not part of the plan. -/
structure Plan where
  alloc : Nat → Vector4
  history : List (Nat × Nat)

def update (f : Nat → Vector4) (k : Nat) (v : Vector4) : Nat → Vector4 := fun j => if j = k then v else f j

def column (f : Nat → Vector4) (ks : List Nat) (a : Axis) : List Nat := ks.map fun k => f k a

def Conserves (blocks : Nat) (caps : Vector4) (f : Nat → Vector4) : Prop :=
  ∀ a ∈ axes, Fits (rule a) (caps a) (column f (List.range blocks) a)

instance (blocks : Nat) (caps : Vector4) (f : Nat → Vector4) : Decidable (Conserves blocks caps f) :=
  inferInstanceAs (Decidable (∀ a ∈ axes, _))

def pair (d k : Nat) : Nat × Nat := if d ≤ k then (d, k) else (k, d)

def maxPerPair : Nat := 2

structure Request where
  receiver : Nat
  donor : Nat
  demand : Vector4
  measured : Vector4

def raised (p : Plan) (q : Request) : Nat → Vector4 :=
  update p.alloc q.receiver fun a => max (p.alloc q.receiver a) (q.demand a)

def left (blocks : Nat) (caps : Vector4) (p : Plan) (q : Request) (a : Axis) : Option Nat :=
  leave (rule a) (caps a) (column (raised p q) ((List.range blocks).erase q.donor) a)
    (raised p q q.donor a) (q.measured a)

/-- The accepted cases of `budget.transfer`. Receipts and block states are checked before this point. -/
def transfer (blocks : Nat) (caps : Vector4) (p : Plan) (q : Request) : Option Plan :=
  if q.receiver < blocks ∧ q.donor < blocks ∧ q.receiver ≠ q.donor ∧ Conserves blocks caps p.alloc ∧
      (∀ a ∈ axes, q.demand a ≤ caps a) ∧ ¬ Conserves blocks caps (raised p q) ∧
      (∀ x ∈ p.history.map (fun h => pair h.1 h.2),
        (p.history.map fun h => pair h.1 h.2).count x ≤ maxPerPair) ∧
      ((p.history.map fun h => pair h.1 h.2).count (pair q.donor q.receiver) < maxPerPair) ∧
      ∀ a ∈ axes, (left blocks caps p q a).isSome then
    some ⟨update (raised p q) q.donor fun a => (left blocks caps p q a).getD 0,
      p.history ++ [(q.donor, q.receiver)]⟩
  else none

/-- An overdrawn pair anywhere in the history prevents even an unrelated transfer. -/
theorem prior_counts_safe {blocks caps p q p'} (h : transfer blocks caps p q = some p') :
    ∀ x ∈ p.history.map (fun h => pair h.1 h.2),
      (p.history.map fun h => pair h.1 h.2).count x ≤ maxPerPair := by
  unfold transfer at h
  split at h
  next ok =>
    obtain ⟨_, _, _, _, _, _, prior, _, _⟩ := ok
    exact prior
  next => cases h

theorem total_erase (r : Rule) (f : Nat → Nat) (d : Nat) (ks : List Nat) (h : d ∈ ks) :
    total r (ks.map f) = total r (f d :: (ks.erase d).map f) := by
  induction ks with
  | nil => cases h
  | cons j js ih =>
    by_cases e : j = d
    · subst e; simp
    · have m : d ∈ js := by simpa [Ne.symm e] using h
      simp only [List.map_cons, total, ih m, List.erase_cons, beq_iff_eq, e, if_false]
      omega

theorem column_update (f : Nat → Vector4) (d : Nat) (v : Vector4) (ks : List Nat) (a : Axis) (h : d ∉ ks) :
    column (update f d v) ks a = column f ks a := by
  apply List.map_congr_left
  intro j m
  have : j ≠ d := fun e => h (e ▸ m)
  simp [update, this]

theorem transfer_safe {blocks caps p q p'} (h : transfer blocks caps p q = some p') :
    Conserves blocks caps p'.alloc ∧
    (∀ a, q.demand a ≤ p'.alloc q.receiver a ∧ p.alloc q.receiver a ≤ p'.alloc q.receiver a ∧
      q.measured a ≤ p'.alloc q.donor a ∧ p'.alloc q.donor a ≤ p.alloc q.donor a) ∧
    ∀ j, j ≠ q.receiver → j ≠ q.donor → p'.alloc j = p.alloc j := by
  unfold transfer at h
  split at h
  next ok =>
    obtain ⟨_, donor, ne, _, _, _, _, _, some_⟩ := ok
    cases h
    have best (a : Axis) : ∃ v, left blocks caps p q a = some v ∧ q.measured a ≤ v ∧ v ≤ raised p q q.donor a ∧
        Fits (rule a) (caps a) (v :: column (raised p q) ((List.range blocks).erase q.donor) a) := by
      match e : left blocks caps p q a with
      | none => have m := some_ a (all_axes a); simp [e] at m
      | some v => exact ⟨v, rfl, (leave_best e).1, (leave_best e).2.1, (leave_best e).2.2.1⟩
    refine ⟨fun a _ => ?_, fun a => ?_, fun j nk nd => ?_⟩
    · obtain ⟨v, e, _, _, fit⟩ := best a
      have erased : q.donor ∉ (List.range blocks).erase q.donor := (List.nodup_range blocks).not_mem_erase
      have same := column_update (raised p q) q.donor (fun a => (left blocks caps p q a).getD 0) _ a erased
      unfold Fits at fit ⊢
      rw [column, total_erase _ _ q.donor _ (List.mem_range.2 donor)]
      unfold column at same
      rw [same]
      simpa [update, e, column] using fit
    · obtain ⟨v, e, enough, le, _⟩ := best a
      have other : raised p q q.donor a = p.alloc q.donor a := by simp [raised, update, Ne.symm ne]
      rw [other] at le
      simp [update, ne, e, raised]
      exact ⟨Nat.le_max_right .., Nat.le_max_left .., enough, le⟩
    · simp [update, raised, nk, nd]
  · cases h

theorem within_map (f g : Nat → Nat) (ks : List Nat) (h : ∀ k ∈ ks, f k ≤ g k) : Within (ks.map f) (ks.map g) := by
  induction ks with
  | nil => trivial
  | cons k ks ih => exact ⟨h k (List.mem_cons_self ..), ih fun j m => h j (List.mem_cons_of_mem _ m)⟩

/-- The failed design that caused the transfer now fits, together with every other measured block. -/
theorem transfer_closes {blocks caps p q p'} (h : transfer blocks caps p q = some p') (measured : Nat → Vector4)
    (receiver : measured q.receiver = q.demand) (donor : measured q.donor = q.measured)
    (others : ∀ j, j < blocks → j ≠ q.receiver → j ≠ q.donor → ∀ a, measured j a ≤ p.alloc j a) :
    Conserves blocks caps measured := by
  obtain ⟨fit, moved, kept⟩ := transfer_safe h
  intro a m
  refine blocks_compose _ _ _ _ (within_map _ _ _ fun j mem => ?_) (fit a m)
  by_cases r : j = q.receiver
  · subst r; rw [receiver]; exact (moved a).1
  · by_cases d : j = q.donor
    · subst d; rw [donor]; exact (moved a).2.2.1
    · rw [kept j r d]; exact others j (List.mem_range.1 mem) r d a

def step (blocks : Nat) (caps : Vector4) (p : Plan) (q : Request) : Plan := (transfer blocks caps p q).getD p

def pairs : Nat → List (Nat × Nat)
  | 0 => []
  | n + 1 => pairs n ++ (List.range n).map fun j => (j, n)

theorem pairs_length (n : Nat) : 2 * (pairs n).length = n * (n - 1) := by
  induction n with
  | zero => rfl
  | succ n ih =>
    simp only [pairs, List.length_append, List.length_map, List.length_range, Nat.mul_add, ih, Nat.add_sub_cancel]
    cases n with
    | zero => rfl
    | succ m => simp only [Nat.add_sub_cancel, Nat.succ_mul, Nat.mul_succ]; omega

theorem mem_pairs {a b n : Nat} (lt : a < b) (bound : b < n) : (a, b) ∈ pairs n := by
  induction n with
  | zero => omega
  | succ n ih =>
    simp only [pairs, List.mem_append, List.mem_map, List.mem_range]
    by_cases e : b = n
    · exact .inr ⟨a, by omega, by rw [e]⟩
    · exact .inl (ih (by omega))

theorem pair_mem {d k n : Nat} (ne : k ≠ d) (hd : d < n) (hk : k < n) : pair d k ∈ pairs n := by
  unfold pair
  split
  · exact mem_pairs (by omega) hk
  · exact mem_pairs (by omega) hd

theorem count_bound (m : Nat) (ps l : List (Nat × Nat)) (cover : ∀ x ∈ l, x ∈ ps) (each : ∀ x, l.count x ≤ m) :
    l.length ≤ m * ps.length := by
  induction ps generalizing l with
  | nil =>
    cases l with
    | nil => exact Nat.zero_le _
    | cons x xs => cases cover x (List.mem_cons_self ..)
  | cons p ps ih =>
    have rest := ih (l.filter (· != p))
      (fun x h => by
        have ⟨mem, ne⟩ := List.mem_filter.1 h
        exact (List.mem_cons.1 (cover x mem)).resolve_left (by simpa using ne))
      (fun x => Nat.le_trans (List.Sublist.count_le (List.filter_sublist l) x) (each x))
    have split : l.length = l.count p + (l.filter (· != p)).length := by
      rw [List.length_eq_countP_add_countP (· == p) (l := l), List.count, List.countP_eq_length_filter (p := fun a => ¬ (a == p) = true)]
      congr 2
      apply List.filter_congr
      intro x _
      by_cases e : x = p <;> simp [bne, e]
    have := each p
    simp only [List.length_cons, Nat.mul_succ]
    omega

structure Bounded (blocks : Nat) (caps : Vector4) (p : Plan) : Prop where
  fits : Conserves blocks caps p.alloc
  known : ∀ x ∈ p.history.map (fun h => pair h.1 h.2), x ∈ pairs blocks
  limited : ∀ x, (p.history.map fun h => pair h.1 h.2).count x ≤ maxPerPair

theorem step_bounded {blocks caps p} (q : Request) (h : Bounded blocks caps p) :
    Bounded blocks caps (step blocks caps p q) := by
  unfold step
  match e : transfer blocks caps p q with
  | none => exact h
  | some p' =>
    have safe := (transfer_safe e).1
    unfold transfer at e
    split at e
    next ok =>
      obtain ⟨receiver, donor, ne, _, _, _, _, count, _⟩ := ok
      cases e
      refine ⟨safe, fun x m => ?_, fun x => ?_⟩
      · simp only [Option.getD_some, List.map_append, List.mem_append, List.map_cons, List.map_nil,
          List.mem_singleton] at m
        rcases m with m | m
        · exact h.known x m
        · subst m; exact pair_mem ne donor receiver
      · simp only [Option.getD_some, List.map_append, List.count_append, List.map_cons, List.map_nil,
          List.count_singleton]
        have := h.limited x
        split
        next same => rw [← beq_iff_eq.1 same]; omega
        next => omega
    · cases e

/-- Any sequence of requests conserves the limits, and at most n(n-1) of them can be accepted. -/
theorem chain_bounded {blocks caps p} (qs : List Request) (h : Bounded blocks caps p) :
    let final := qs.foldl (step blocks caps) p
    Conserves blocks caps final.alloc ∧ final.history.length ≤ blocks * (blocks - 1) := by
  have all : Bounded blocks caps (qs.foldl (step blocks caps) p) := by
    induction qs generalizing p with
    | nil => exact h
    | cons q qs ih => exact ih (step_bounded q h)
  refine ⟨all.fits, ?_⟩
  have := count_bound maxPerPair (pairs blocks) _ all.known all.limited
  rw [← pairs_length]
  simpa using this

/-- A proposed Level 1 change has no effect until both Work measurements agree. -/
def applicable (one exhausted current pairEqual balanced veto : Bool) : Bool :=
  one && exhausted && current && pairEqual && balanced && !veto

theorem applicable_iff (one exhausted current pairEqual balanced veto : Bool) :
    applicable one exhausted current pairEqual balanced veto = true ↔
    one = true ∧ exhausted = true ∧ current = true ∧ pairEqual = true ∧ balanced = true ∧ veto = false := by
  simp [applicable, and_assoc]

theorem veto_stops (one exhausted current pairEqual balanced : Bool) :
    applicable one exhausted current pairEqual balanced true = false := by
  simp [applicable]

end Budget
