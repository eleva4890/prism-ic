import Std

namespace Dag

/-- What an unlock edge requires of its predecessor. -/
inductive Rule where
  | pass | frozen
  deriving DecidableEq, Repr

/-- Nodes are numbered in name order. A guarded node is an L2 or L3 Work. -/
structure Node where
  id : Nat
  guarded : Bool
  binds : List (Nat × Nat)
  unlocks : List (Nat × Rule)
  deriving DecidableEq, Repr

def parents (n : Node) : List Nat := n.binds.map Prod.fst ++ n.unlocks.map Prod.fst

def ready (done : List Nat) (n : Node) : Bool := (parents n).all fun p => done.contains p

/-! ### Compilation -/

/-- Take the first ready node until none is left. Returns the order and the blocked remainder. -/
def schedule : Nat → List Nat → List Node → List Node × List Node
  | 0, _, rest => ([], rest)
  | fuel + 1, done, rest =>
    match rest.find? (ready done) with
    | none => ([], rest)
    | some n =>
      let (order, blocked) := schedule fuel (n.id :: done) (rest.erase n)
      (n :: order, blocked)

/-- Nodes that every unlock path enters through the gate. Binds do not count. -/
def dominated (gate : Nat) : List Nat → List Node → List Nat
  | found, [] => found
  | found, n :: rest =>
    if n.id = gate ∨ (n.unlocks ≠ [] ∧ ∀ u ∈ n.unlocks, u.1 ∈ found) then dominated gate (n.id :: found) rest
    else dominated gate found rest

inductive Failure where
  | duplicate | gateRule | cycle | bypass
  deriving DecidableEq, Repr

def compile (gate : Nat) (nodes : List Node) : Except Failure (List Node) :=
  if ¬ (nodes.map Node.id).Nodup then .error .duplicate
  else if ∃ n ∈ nodes, ∃ u ∈ n.unlocks, u.1 = gate ∧ u.2 ≠ .frozen then .error .gateRule
  else
    let (order, blocked) := schedule nodes.length [] nodes
    if blocked ≠ [] then .error .cycle
    else if ∃ n ∈ order, n.guarded = true ∧ n.id ∉ dominated gate [] order then .error .bypass
    else .ok order

/-- Every parent comes earlier and no identifier repeats. -/
def Ordered : List Nat → List Node → Prop
  | _, [] => True
  | done, n :: rest => (∀ p ∈ parents n, p ∈ done) ∧ n.id ∉ done ∧ Ordered (n.id :: done) rest

theorem ready_iff (done : List Nat) (n : Node) : ready done n = true ↔ ∀ p ∈ parents n, p ∈ done := by
  simp [ready, List.all_eq_true]

theorem erase_fresh (rest : List Node) (n : Node) (unique : (rest.map Node.id).Nodup) (h : n ∈ rest) :
    ∀ m ∈ rest.erase n, m.id ≠ n.id := by
  induction rest with
  | nil => cases h
  | cons k ks ih =>
    have ⟨new, unique⟩ := List.nodup_cons.1 unique
    intro m hm
    by_cases e : k = n
    · subst e
      rw [List.erase_cons_head] at hm
      intro same
      exact new (same ▸ List.mem_map_of_mem Node.id hm)
    · have inKs : n ∈ ks := (List.mem_cons.1 h).resolve_left (Ne.symm e)
      rw [List.erase_cons_tail (by simpa using e)] at hm
      rcases List.mem_cons.1 hm with same | hm
      · subst same
        intro same
        exact new (same ▸ List.mem_map_of_mem Node.id inKs)
      · exact ih unique inKs m hm

theorem schedule_ordered (fuel : Nat) (done : List Nat) (rest : List Node) (unique : (rest.map Node.id).Nodup)
    (fresh : ∀ n ∈ rest, n.id ∉ done) : Ordered done (schedule fuel done rest).1 := by
  induction fuel generalizing done rest with
  | zero => trivial
  | succ fuel ih =>
    unfold schedule
    split
    · trivial
    next n found =>
      have mem := List.mem_of_find?_eq_some found
      have ok := List.find?_some found
      refine ⟨(ready_iff _ _).1 ok, fresh n mem, ih _ _ ?_ ?_⟩
      · exact unique.sublist ((List.erase_sublist n rest).map _)
      · intro m hm bad
        rcases List.mem_cons.1 bad with e | e
        · exact erase_fresh rest n unique mem m hm e
        · exact fresh m (List.mem_of_mem_erase hm) e

theorem schedule_members (fuel : Nat) (done : List Nat) (rest : List Node) (n : Node) :
    n ∈ rest ↔ n ∈ (schedule fuel done rest).1 ∨ n ∈ (schedule fuel done rest).2 := by
  induction fuel generalizing done rest with
  | zero => simp [schedule]
  | succ fuel ih =>
    unfold schedule
    split
    · simp
    next m found =>
      have mem := List.mem_of_find?_eq_some found
      simp only [List.mem_cons, or_assoc, ← ih]
      constructor
      · intro h
        by_cases e : n = m
        · exact .inl e
        · exact .inr ((List.mem_erase_of_ne e).2 h)
      · rintro (e | h)
        · exact e ▸ mem
        · exact List.mem_of_mem_erase h

/-- With enough fuel the remainder is really blocked. No node in it has all parents placed. -/
theorem schedule_blocked (fuel : Nat) (done : List Nat) (rest : List Node) (enough : rest.length ≤ fuel)
    (n : Node) (stuck : n ∈ (schedule fuel done rest).2) :
    ∃ p ∈ parents n, p ∉ done ∧ p ∉ (schedule fuel done rest).1.map Node.id := by
  induction fuel generalizing done rest with
  | zero =>
    cases rest with
    | nil => cases stuck
    | cons => simp at enough
  | succ fuel ih =>
    unfold schedule at stuck ⊢
    split at stuck
    next none_ =>
      have no := List.find?_eq_none.1 none_ n stuck
      simpa [ready, List.all_eq_true] using no
    next m found =>
      have mem := List.mem_of_find?_eq_some found
      have ⟨p, isParent, out, notLater⟩ := ih (m.id :: done) (rest.erase m)
        (by rw [List.length_erase_of_mem mem]; omega) stuck
      simp only [List.mem_cons, not_or] at out
      exact ⟨p, isParent, out.2, by simp only [List.map_cons, List.mem_cons, not_or]; exact ⟨out.1, notLater⟩⟩

theorem ordered_placed (done : List Nat) (good : List Node) (placed : Nat → Prop) (ordered : Ordered done good)
    (start : ∀ p ∈ done, placed p) (closed : ∀ n ∈ good, (∀ p ∈ parents n, placed p) → placed n.id) :
    ∀ n ∈ good, placed n.id := by
  induction good generalizing done with
  | nil => intro n h; cases h
  | cons m rest ih =>
    have here := closed m (List.mem_cons_self ..) fun p h => start p (ordered.1 p h)
    intro n h
    rcases List.mem_cons.1 h with e | h
    · exact e ▸ here
    · refine ih (m.id :: done) ordered.2.2 (fun p h => ?_) (fun k hk => closed k (List.mem_cons_of_mem _ hk)) n h
      rcases List.mem_cons.1 h with e | h
      · exact e ▸ here
      · exact start p h

/-- A cycle is reported only when no order exists at all. -/
theorem schedule_complete (nodes order : List Node) (ordered : Ordered [] order)
    (all : ∀ n, n ∈ nodes ↔ n ∈ order) : (schedule nodes.length [] nodes).2 = [] := by
  have split := schedule_members nodes.length [] nodes
  have stuck := schedule_blocked nodes.length [] nodes (Nat.le_refl _)
  generalize schedule nodes.length [] nodes = result at *
  have placed := ordered_placed [] order (fun p => p ∈ result.1.map Node.id) ordered (fun _ h => by cases h)
    (fun n h parents_ => by
      rcases (split n).1 ((all n).2 h) with done | blocked
      · exact List.mem_map_of_mem Node.id done
      · obtain ⟨p, isParent, _, missing⟩ := stuck n blocked
        exact absurd (parents_ p isParent) missing)
  apply List.eq_nil_iff_forall_not_mem.2
  intro n blocked
  obtain ⟨p, isParent, _, missing⟩ := stuck n blocked
  have member := (all n).1 ((split n).2 (.inr blocked))
  -- The blocked node's parent belongs to the order, because every order lists parents first.
  have known : ∀ (done : List Nat) (good : List Node), Ordered done good → n ∈ good →
      p ∈ done ∨ p ∈ good.map Node.id := by
    intro done good
    induction good generalizing done with
    | nil => intro _ h; cases h
    | cons m rest ih =>
      intro o h
      rcases List.mem_cons.1 h with e | h
      · subst e; exact .inl (o.1 p isParent)
      · rcases ih _ o.2.2 h with q | q
        · rcases List.mem_cons.1 q with e | q
          · exact .inr (by simp [e])
          · exact .inl q
        · exact .inr (List.mem_cons_of_mem _ q)
  rcases known [] order ordered member with q | q
  · cases q
  · obtain ⟨m, hm, e⟩ := List.mem_map.1 q
    exact missing (e ▸ placed m hm)

/-- The gate is on every unlock path into the node, and the node has such a path. -/
inductive Gated (gate : Nat) (order : List Node) : Nat → Prop
  | root : Gated gate order gate
  | step (n : Node) : n ∈ order → n.unlocks ≠ [] → (∀ u ∈ n.unlocks, Gated gate order u.1) → Gated gate order n.id

theorem dominated_gated (gate : Nat) (all rest : List Node) (found : List Nat) (sub : ∀ n ∈ rest, n ∈ all)
    (h : ∀ i ∈ found, Gated gate all i) : ∀ i ∈ dominated gate found rest, Gated gate all i := by
  induction rest generalizing found with
  | nil => exact h
  | cons n rest ih =>
    have later : ∀ m ∈ rest, m ∈ all := fun m hm => sub m (List.mem_cons_of_mem _ hm)
    unfold dominated
    split
    next ok =>
      refine ih _ later fun i hi => ?_
      rcases List.mem_cons.1 hi with e | hi
      · subst e
        rcases ok with e | ⟨some_, all_⟩
        · exact e ▸ .root
        · exact .step n (sub n (List.mem_cons_self ..)) some_ fun u hu => h _ (all_ u hu)
      · exact h i hi
    next => exact ih found later h

structure Compiled (gate : Nat) (nodes order : List Node) : Prop where
  same : ∀ n, n ∈ nodes ↔ n ∈ order
  ordered : Ordered [] order
  gateRule : ∀ n ∈ order, ∀ u ∈ n.unlocks, u.1 = gate → u.2 = .frozen
  guarded : ∀ n ∈ order, n.guarded = true → Gated gate order n.id

theorem compile_sound {gate nodes order} (h : compile gate nodes = .ok order) : Compiled gate nodes order := by
  unfold compile at h
  split at h
  · cases h
  next unique =>
    split at h
    · cases h
    next rule =>
      have ordered := schedule_ordered nodes.length [] nodes (Decidable.not_not.1 unique) (fun _ _ h => by cases h)
      have members := schedule_members nodes.length [] nodes
      generalize schedule nodes.length [] nodes = result at *
      obtain ⟨found, blocked⟩ := result
      simp only at h ordered members
      split at h
      · cases h
      next none_ =>
        have none_ := Decidable.not_not.1 none_
        subst none_
        split at h
        · cases h
        next guard =>
          cases h
          have same : ∀ n, n ∈ nodes ↔ n ∈ order := fun n => by simpa using members n
          refine ⟨same, ordered, fun n hn u hu e => ?_, fun n hn g => ?_⟩
          · apply Decidable.byContradiction
            intro bad
            exact rule ⟨n, (same n).2 hn, u, hu, e, bad⟩
          · apply dominated_gated gate order order [] (fun _ h => h) (fun _ h => by cases h)
            apply Decidable.byContradiction
            intro bad
            exact guard ⟨n, hn, g, bad⟩

/-! ### Evaluation -/

/-- A stored receipt. All digests are abstract identifiers of the complete hashed contents. -/
structure Receipt where
  env : Nat
  subject : Nat
  inputs : List ((Nat × Nat) × Nat)
  frozen : Bool
  deriving DecidableEq, Repr

structure World where
  env : Nat
  subject : Nat → Nat
  port : Nat × Nat → Nat
  receipt : Nat → Option Receipt

structure Result where
  valid : Bool
  unlocked : Bool
  frozen : Bool
  deriving DecidableEq, Repr

def inputs (w : World) (n : Node) : List ((Nat × Nat) × Nat) := n.binds.map fun b => (b, w.port b)

/-- Recorded and current inputs are key-unique maps, so equal members mean equal maps. -/
def sameInputs (a b : List ((Nat × Nat) × Nat)) : Bool := a.all (b.contains ·) && b.all (a.contains ·)

def judge (w : World) (n : Node) (known : Nat → Result) : Result :=
  let valid := match w.receipt n.id with
    | none => false
    | some r => r.env == w.env && r.subject == w.subject n.id && sameInputs r.inputs (inputs w n) &&
        n.binds.all fun b => (known b.1).valid
  ⟨valid, n.unlocks.all fun u => (known u.1).unlocked && (known u.1).valid && (u.2 != .frozen || (known u.1).frozen),
    valid && ((w.receipt n.id).map Receipt.frozen).getD false⟩

def lookup (results : List (Nat × Result)) (id : Nat) : Result :=
  ((results.find? (·.1 == id)).map Prod.snd).getD ⟨false, false, false⟩

def evaluate (w : World) (results : List (Nat × Result)) : List Node → List (Nat × Result)
  | [] => results
  | n :: rest => evaluate w ((n.id, judge w n (lookup results)) :: results) rest

/-- `verify` or `reverify`. Every other state keeps the receipt or waits. -/
def starts (n : Node) (known : Nat → Result) : Bool :=
  !(known n.id).valid && (known n.id).unlocked && n.binds.all fun b => (known b.1).valid

theorem judge_congr (w : World) (n : Node) (f g : Nat → Result) (h : ∀ p ∈ parents n, f p = g p) :
    judge w n f = judge w n g := by
  have b : (n.binds.all fun b => (f b.1).valid) = n.binds.all fun b => (g b.1).valid := by
    rw [Bool.eq_iff_iff, List.all_eq_true, List.all_eq_true]
    constructor <;> intro k x hx <;> have := k x hx <;>
      simpa [h x.1 (List.mem_append_left _ (List.mem_map_of_mem Prod.fst hx))] using this
  have u : (n.unlocks.all fun u => (f u.1).unlocked && (f u.1).valid && (u.2 != .frozen || (f u.1).frozen)) =
      n.unlocks.all fun u => (g u.1).unlocked && (g u.1).valid && (u.2 != .frozen || (g u.1).frozen) := by
    rw [Bool.eq_iff_iff, List.all_eq_true, List.all_eq_true]
    constructor <;> intro k x hx <;> have := k x hx <;>
      simpa [h x.1 (List.mem_append_right _ (List.mem_map_of_mem Prod.fst hx))] using this
  simp only [judge, b, u]

theorem lookup_cons (results : List (Nat × Result)) (i j : Nat) (r : Result) :
    lookup ((i, r) :: results) j = if i = j then r else lookup results j := by
  by_cases h : i = j <;> simp [lookup, h]

/-- One pass in topological order solves the evaluation equations for every node. -/
theorem evaluate_fixpoint (w : World) (done : List Nat) (order : List Node) (results : List (Nat × Result))
    (h : Ordered done order) :
    (∀ i ∈ done, lookup (evaluate w results order) i = lookup results i) ∧
    ∀ n ∈ order, lookup (evaluate w results order) n.id = judge w n (lookup (evaluate w results order)) := by
  induction order generalizing done results with
  | nil => exact ⟨fun _ _ => rfl, fun _ h => by cases h⟩
  | cons m rest ih =>
    obtain ⟨early, new, later⟩ := h
    have ⟨keep, solve⟩ := ih (m.id :: done) ((m.id, judge w m (lookup results)) :: results) later
    have old : ∀ i ∈ done, lookup (evaluate w results (m :: rest)) i = lookup results i := by
      intro i hi
      have ne : m.id ≠ i := fun e => new (e ▸ hi)
      rw [evaluate, keep i (List.mem_cons_of_mem _ hi), lookup_cons, if_neg ne]
    refine ⟨old, fun n hn => ?_⟩
    rcases List.mem_cons.1 hn with e | hn
    · subst e
      rw [evaluate, keep _ (List.mem_cons_self ..), lookup_cons, if_pos rfl]
      exact judge_congr w n _ _ fun p hp => (old p (early p hp)).symm
    · exact solve n hn

def final (w : World) (order : List Node) : Nat → Result := lookup (evaluate w [] order)

theorem final_eq {gate nodes order} (c : Compiled gate nodes order) (w : World) {n : Node} (h : n ∈ order) :
    final w order n.id = judge w n (final w order) := (evaluate_fixpoint w [] order [] c.ordered).2 n h

/-- No L2 or L3 Work is released before the gate itself is valid and frozen. -/
theorem gate_first {gate nodes order} (c : Compiled gate nodes order) (w : World) {n : Node} (h : n ∈ order)
    (guarded : n.guarded = true) (other : n.id ≠ gate) (released : (final w order n.id).unlocked = true) :
    (final w order gate).valid = true ∧ (final w order gate).frozen = true := by
  have path := c.guarded n h guarded
  clear guarded h
  generalize n.id = i at *
  induction path with
  | root => exact absurd rfl other
  | step m hm some_ _ ih =>
    rw [final_eq c w hm] at released
    simp only [judge, List.all_eq_true, Bool.and_eq_true, Bool.or_eq_true] at released
    match e : m.unlocks, some_ with
    | u :: _, _ =>
      have mem : u ∈ m.unlocks := by rw [e]; exact List.mem_cons_self ..
      have ⟨⟨open_, valid⟩, rule⟩ := released u mem
      by_cases g : u.1 = gate
      · have frozen := c.gateRule m hm u mem g
        rw [← g]
        exact ⟨valid, rule.resolve_left (by simp [frozen])⟩
      · exact ih u mem g open_

theorem start_needs_gate {gate nodes order} (c : Compiled gate nodes order) (w : World) {n : Node} (h : n ∈ order)
    (guarded : n.guarded = true) (other : n.id ≠ gate) (go : starts n (final w order) = true) :
    (final w order gate).valid = true ∧ (final w order gate).frozen = true := by
  simp only [starts, Bool.and_eq_true] at go
  exact gate_first c w h guarded other go.1.2

theorem sameInputs_iff (a b : List ((Nat × Nat) × Nat)) : sameInputs a b = true ↔ ∀ x, x ∈ a ↔ x ∈ b := by
  have elem (x : (Nat × Nat) × Nat) (l : List ((Nat × Nat) × Nat)) : l.contains x = true ↔ x ∈ l := by simp
  simp only [sameInputs, Bool.and_eq_true, List.all_eq_true, elem]
  exact ⟨fun ⟨p, q⟩ x => ⟨p x, q x⟩, fun h => ⟨fun x => (h x).1, fun x => (h x).2⟩⟩

/-- Exactly what a valid node relies on. Added, removed and changed inputs all break it. -/
theorem valid_iff {gate nodes order} (c : Compiled gate nodes order) (w : World) {n : Node} (h : n ∈ order) :
    (final w order n.id).valid = true ↔ ∃ r, w.receipt n.id = some r ∧ r.env = w.env ∧ r.subject = w.subject n.id ∧
      (∀ x, x ∈ r.inputs ↔ x ∈ inputs w n) ∧ ∀ b ∈ n.binds, (final w order b.1).valid = true := by
  rw [final_eq c w h]
  simp only [judge]
  cases w.receipt n.id with
  | none => simp
  | some r => simp [sameInputs_iff, and_assoc]

inductive Upstream (order : List Node) : Node → Node → Prop
  | direct {n m : Node} {b} : m ∈ order → b ∈ n.binds → b.1 = m.id → Upstream order n m
  | step {n m k : Node} {b} : m ∈ order → b ∈ n.binds → b.1 = m.id → Upstream order m k → Upstream order n k

/-- A valid node never rests on an unverified or stale node, however far upstream. -/
theorem valid_upstream {gate nodes order} (c : Compiled gate nodes order) (w : World) {n k : Node} (h : n ∈ order)
    (path : Upstream order n k) (valid : (final w order n.id).valid = true) : (final w order k.id).valid = true := by
  induction path with
  | direct _ hb e =>
    obtain ⟨_, _, _, _, _, up⟩ := (valid_iff c w h).1 valid
    exact e ▸ up _ hb
  | step hm hb e _ ih =>
    obtain ⟨_, _, _, _, _, up⟩ := (valid_iff c w h).1 valid
    exact ih hm (e ▸ up _ hb)

/-- An upstream edit that is verified again and exports the same values leaves the old receipt usable. -/
theorem early_cutoff {gate nodes order} (c : Compiled gate nodes order) (w w' : World) {n : Node} (h : n ∈ order)
    (receipt : w'.receipt n.id = w.receipt n.id) (env : w'.env = w.env) (subject : w'.subject n.id = w.subject n.id)
    (ports : ∀ b ∈ n.binds, w'.port b = w.port b) (verified : ∀ b ∈ n.binds, (final w' order b.1).valid = true)
    (valid : (final w order n.id).valid = true) : (final w' order n.id).valid = true := by
  obtain ⟨r, found, e, s, same, _⟩ := (valid_iff c w h).1 valid
  have current : inputs w' n = inputs w n := List.map_congr_left fun b hb => by rw [ports b hb]
  exact (valid_iff c w' h).2 ⟨r, receipt ▸ found, env ▸ e, subject ▸ s, current ▸ same, verified⟩

end Dag
