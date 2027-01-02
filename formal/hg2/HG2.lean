import Std

namespace HG2

inductive Choice where
  | Ship | NextEpoch | Reject | Hold | EarlyPivot | Unknown
  deriving DecidableEq, Repr

inductive Effect where
  | Ship | NextEpoch | Reject | Hold
  deriving DecidableEq, Repr

/-- Verified means that the distinct HG2 assertion and current binding both held.
    Pivot is a checked counterexample with an explicit inventory of unassessed checks. -/
def evaluate (choice : Choice) (ready pivot verified : Bool) : Option Effect :=
  if !verified then none else
  match choice with
  | .Ship => if ready && !pivot then some .Ship else none
  | .NextEpoch => if ready && !pivot then some .NextEpoch else none
  | .EarlyPivot => if !ready && pivot then some .NextEpoch else none
  | .Reject => some .Reject
  | .Hold => some .Hold
  | .Unknown => none

theorem ship_iff (c : Choice) (r p v : Bool) :
    evaluate c r p v = some .Ship ↔ c = .Ship ∧ r = true ∧ p = false ∧ v = true := by
  cases c <;> cases r <;> cases p <;> cases v <;> decide

theorem no_unsigned (c : Choice) (r p : Bool) : evaluate c r p false = none := by
  rfl

theorem pivot_iff (r p v : Bool) :
    evaluate .EarlyPivot r p v = some .NextEpoch ↔ r = false ∧ p = true ∧ v = true := by
  cases r <;> cases p <;> cases v <;> decide

/-- Checked quantity and cap use a single frozen unit. Binding to the source and
    matching the unassessed inventory are checked separately by both endpoints. -/
def violation (failed : Bool) (worst maximum : Nat) : Bool :=
  failed && decide (maximum < worst) && decide (worst < 9007199254740992)

theorem violation_iff (f : Bool) (w m : Nat) :
    violation f w m = true ↔ f = true ∧ m < w ∧ w < 9007199254740992 := by
  simp [violation, and_assoc]

theorem measured_pivot_iff (ready verified bound gaps failed : Bool) (worst maximum : Nat) :
    evaluate .EarlyPivot ready (violation failed worst maximum && bound && gaps) verified =
        some .NextEpoch ↔
      ready = false ∧ failed = true ∧ maximum < worst ∧ worst < 9007199254740992 ∧
        bound = true ∧ gaps = true ∧ verified = true := by
  simp [pivot_iff, violation_iff, and_assoc]

theorem pivot_only (r p v : Bool) (e : Effect)
    (h : evaluate .EarlyPivot r p v = some e) : e = .NextEpoch := by
  cases r <;> cases p <;> cases v <;> simp [evaluate] at h <;> exact h.symm

theorem blocked (c : Choice) (p v : Bool) (reasons : List String)
    (h : reasons ≠ []) : evaluate c reasons.isEmpty p v ≠ some .Ship := by
  intro s
  have clear := ((ship_iff c reasons.isEmpty p v).mp s).2.1
  cases reasons <;> simp_all

/-- A complete, nonempty set of corresponding reviewed artifacts. -/
def releaseAll (c : Choice) (r p v current sameRoles : Bool) (matchesByRole : List Bool) : Bool :=
  decide (evaluate c r p v = some .Ship) && current && sameRoles &&
    decide (matchesByRole ≠ []) && matchesByRole.all id

theorem all_artifacts_iff (c : Choice) (r p v current sameRoles : Bool) (xs : List Bool) :
    releaseAll c r p v current sameRoles xs = true ↔
      c = .Ship ∧ r = true ∧ p = false ∧ v = true ∧ current = true ∧
      sameRoles = true ∧ xs ≠ [] ∧ ∀ x ∈ xs, x = true := by
  simp [releaseAll, ship_iff, List.all_eq_true, and_assoc]

def release (c : Choice) (r p v current archive tests lvs : Bool) : Bool :=
  releaseAll c r p v current true [archive, tests, lvs]

theorem release_iff (c : Choice) (r p v current archive tests lvs : Bool) :
    release c r p v current archive tests lvs = true ↔
      c = .Ship ∧ r = true ∧ p = false ∧ v = true ∧ current = true ∧ archive = true ∧ tests = true ∧ lvs = true := by
  simp [release, releaseAll, ship_iff, and_assoc]

theorem stale_or_changed (c : Choice) (r p v current archive tests lvs : Bool)
    (h : current = false ∨ archive = false ∨ tests = false ∨ lvs = false) :
    release c r p v current archive tests lvs = false := by
  rcases h with h | h | h | h <;> simp [release, releaseAll, h]

/-- Local arithmetic may be available with no current Work. Only verified evidence
    admits the chain, and each downstream gate also needs its own checks. -/
def nodeValid (fresh complete : Bool) (parents : List Bool) : Bool :=
  fresh && complete && parents.all id

theorem node_valid_iff (fresh complete : Bool) (parents : List Bool) :
    nodeValid fresh complete parents = true ↔
      fresh = true ∧ complete = true ∧ ∀ p ∈ parents, p = true := by
  simp [nodeValid, List.all_eq_true, and_assoc]

def gates (fresh work budget integrated : Bool) : Bool × Bool × Bool :=
  let w := nodeValid fresh work []
  let a := nodeValid fresh budget [w]
  (w, a, nodeValid fresh integrated [w, a])

def tapeout (integrated clear : Bool) : Bool := integrated && clear

/-- CI can be current only on a separate run. Re-running the producer keeps its run ID. -/
def ciFresh (generated measured : Nat) (latest success bound matched assigned : Bool) : Bool :=
  decide (generated ≠ measured) && latest && success && bound && matched && assigned

theorem ci_fresh_iff (g m : Nat) (l s b x a : Bool) :
    ciFresh g m l s b x a = true ↔ g ≠ m ∧ l = true ∧ s = true ∧ b = true ∧ x = true ∧ a = true := by
  simp [ciFresh, and_assoc]

theorem valid_chain (f w a i : Bool) :
    (gates f w a i).2.2 = true ↔ f = true ∧ w = true ∧ a = true ∧ i = true := by
  cases f <;> cases w <;> cases a <;> cases i <;> decide

theorem no_partial (f w a i : Bool) (h : f = false ∨ w = false) :
    gates f w a i = (false, false, false) := by
  rcases h with h | h <;> simp [gates, nodeValid, h]

theorem no_budget (f w i : Bool) : (gates f w false i).2 = (false, false) := by
  simp [gates, nodeValid]

theorem submission_iff (c : Choice) (f w a i clear p v current archive tests lvs : Bool) :
    release c (tapeout (gates f w a i).2.2 clear) p v current archive tests lvs = true ↔
      c = .Ship ∧ f = true ∧ w = true ∧ a = true ∧ i = true ∧ clear = true ∧
      p = false ∧ v = true ∧ current = true ∧ archive = true ∧ tests = true ∧ lvs = true := by
  rw [release_iff, tapeout, Bool.and_eq_true, valid_chain]
  simp [and_assoc]

theorem no_self_release (c : Choice) (g : Nat) (l s b x assigned other w a i clear p v current archive tests lvs : Bool) :
    release c (tapeout (gates (ciFresh g g l s b x assigned && other) w a i).2.2 clear)
        p v current archive tests lvs = false := by
  simp [ciFresh, gates, nodeValid, tapeout, release, releaseAll, evaluate]
  <;> cases c <;> cases v <;> cases p <;> simp

theorem no_unassigned_release (c : Choice) (g m : Nat) (l s b x other w a i clear p v current archive tests lvs : Bool) :
    release c (tapeout (gates (ciFresh g m l s b x false && other) w a i).2.2 clear)
        p v current archive tests lvs = false := by
  simp [ciFresh, gates, nodeValid, tapeout, release, releaseAll, evaluate]
  <;> cases c <;> cases v <;> cases p <;> simp

def productionProfile (referenceOnly : Bool) (approved selected : String) : Bool :=
  !referenceOnly && decide (approved = selected) &&
    decide (selected ≠ "ttsky26e") && decide (selected ≠ "ttsky27a")

theorem production_iff (r : Bool) (a s : String) :
    productionProfile r a s = true ↔
      r = false ∧ a = s ∧ s ≠ "ttsky26e" ∧ s ≠ "ttsky27a" := by
  simp [productionProfile, and_assoc]

theorem no_reference_release (c : Choice) (r : Bool) (a s : String)
    (integrated clear pivot verified current archive tests lvs : Bool)
    (h : r = true ∨ a ≠ s ∨ s = "ttsky26e" ∨ s = "ttsky27a") :
    release c (tapeout integrated (productionProfile r a s && clear))
        pivot verified current archive tests lvs = false := by
  apply Bool.eq_false_iff.mpr
  intro passed
  have ready := ((release_iff ..).mp passed).2.1
  simp only [tapeout, Bool.and_eq_true] at ready
  have profile := (production_iff r a s).mp ready.2.1
  obtain ⟨h1, h2, h3, h4⟩ := profile
  rcases h with h | h | h | h
  · simp [h] at h1
  · exact h h2
  · exact h3 h
  · exact h4 h

/-- No empty checklist, superseded audit or implied approval from an unknown verdict. -/
def clearance (current : Bool) (verdict : String) (risks : List String) : Bool :=
  current && decide (verdict = "PASS" ∨ verdict = "WARN") &&
    decide (risks ≠ []) && risks.all (fun s => decide (s = "Pass"))

theorem clearance_iff (current : Bool) (verdict : String) (risks : List String) :
    clearance current verdict risks = true ↔
      current = true ∧ (verdict = "PASS" ∨ verdict = "WARN") ∧
      risks ≠ [] ∧ ∀ s ∈ risks, s = "Pass" := by
  simp [clearance, List.all_eq_true, and_assoc]

theorem release_requires_coverage (c : Choice) (verdict : String) (risks : List String)
    (fresh integrated clear pivot verified current archive tests lvs : Bool)
    (h : release c (tapeout integrated (clear && clearance fresh verdict risks))
         pivot verified current archive tests lvs = true) :
    fresh = true ∧ (verdict = "PASS" ∨ verdict = "WARN") ∧
      risks ≠ [] ∧ ∀ s ∈ risks, s = "Pass" := by
  have ready := ((release_iff ..).mp h).2.1
  simp only [tapeout, Bool.and_eq_true] at ready
  exact (clearance_iff ..).mp ready.2.2

theorem veto_stops_release (c : Choice) (risks : List String)
    (fresh integrated clear pivot verified current archive tests lvs : Bool) :
    release c (tapeout integrated (clear && clearance fresh "VETO" risks))
         pivot verified current archive tests lvs = false := by
  apply Bool.eq_false_iff.mpr
  intro h
  have verdict := (release_requires_coverage _ _ _ _ _ _ _ _ _ _ _ _ h).2.1
  simp at verdict

/-- The immutable identity contains the Work head, active HG1 record and approved
    scope. Git traversal and signature verification supply these observations. -/
abbrev Scope := String × String × String

/-- Presentation, before and after signing, then both sides of preflight. -/
def sameScope (approved : Scope) (observations : List Scope) : Bool :=
  decide (observations.length = 5) && observations.all (fun seen => decide (seen = approved))

theorem same_scope_iff (approved : Scope) (xs : List Scope) :
    sameScope approved xs = true ↔ xs.length = 5 ∧ ∀ seen ∈ xs, seen = approved := by
  simp [sameScope, List.all_eq_true]

theorem release_requires_scope (c : Choice) (approved : Scope) (xs : List Scope)
    (ready pivot verified current archive tests lvs : Bool)
    (h : release c ready pivot verified (current && sameScope approved xs) archive tests lvs = true) :
    xs.length = 5 ∧ ∀ seen ∈ xs, seen = approved := by
  have fresh := ((release_iff ..).mp h).2.2.2.2.1
  simp only [Bool.and_eq_true] at fresh
  exact (same_scope_iff ..).mp fresh.2

theorem scope_change_stops_release (c : Choice) (approved altered : Scope) (before after : List Scope)
    (ready pivot verified current archive tests lvs : Bool) (h : altered ≠ approved) :
    release c ready pivot verified (current && sameScope approved (before ++ altered :: after))
        archive tests lvs = false := by
  apply Bool.eq_false_iff.mpr
  intro accepted
  have bound := release_requires_scope _ _ _ _ _ _ _ _ _ _ accepted
  exact h (bound.2 altered (by simp))

-- First measured reference transition. The binding includes the complete draft
-- and its signed parent decision. An earlier receipt can never qualify.
def freshGeneration (current observed : Nat) (frozen approved carried bound : Bool) : Bool :=
  current == 2 && observed == current && !frozen && !approved && !carried && bound

theorem fresh_generation_iff (c o : Nat) (f a r b : Bool) :
    freshGeneration c o f a r b = true ↔
    c = 2 ∧ o = c ∧ f = false ∧ a = false ∧ r = false ∧ b = true := by
  simp [freshGeneration, and_assoc]

theorem old_receipt_denied (c o : Nat) (f a r b : Bool) (h : o < c) :
    freshGeneration c o f a r b = false := by
  apply Bool.eq_false_iff.mpr
  intro accepted
  exact (Nat.ne_of_lt h) ((fresh_generation_iff ..).mp accepted).2.1

-- Generic-chip Epoch 1 -> 2 transition admissibility (Epoch 3+ stays held).
def chipEpochTransitionAdmissible (fromEpoch toEpoch : Nat)
    (parentNextEpoch priorRetired obligationsAccounted duplicateTransition : Bool) : Bool :=
  (fromEpoch == 1) && (toEpoch == 2) &&
    parentNextEpoch && priorRetired && obligationsAccounted && !duplicateTransition

theorem chip_epoch_transition_iff (fromEpoch toEpoch : Nat)
    (parentNextEpoch priorRetired obligationsAccounted duplicateTransition : Bool) :
    chipEpochTransitionAdmissible fromEpoch toEpoch
      parentNextEpoch priorRetired obligationsAccounted duplicateTransition = true ↔
      fromEpoch = 1 ∧ toEpoch = 2 ∧
      parentNextEpoch = true ∧ priorRetired = true ∧
      obligationsAccounted = true ∧ duplicateTransition = false := by
  simp [chipEpochTransitionAdmissible, and_assoc]

theorem epoch3_transition_denied (fromEpoch toEpoch : Nat)
    (parentNextEpoch priorRetired obligationsAccounted duplicateTransition : Bool)
    (h : toEpoch ≥ 3) :
    chipEpochTransitionAdmissible fromEpoch toEpoch
      parentNextEpoch priorRetired obligationsAccounted duplicateTransition = false := by
  apply Bool.eq_false_iff.mpr
  intro accepted
  have eq2 := ((chip_epoch_transition_iff ..).mp accepted).2.1
  omega

theorem duplicate_transition_denied (fromEpoch toEpoch : Nat)
    (parentNextEpoch priorRetired obligationsAccounted : Bool) :
    chipEpochTransitionAdmissible fromEpoch toEpoch
      parentNextEpoch priorRetired obligationsAccounted true = false := by
  simp [chipEpochTransitionAdmissible]

theorem unaccounted_obligations_denied (fromEpoch toEpoch : Nat)
    (parentNextEpoch priorRetired duplicateTransition : Bool) :
    chipEpochTransitionAdmissible fromEpoch toEpoch
      parentNextEpoch priorRetired false duplicateTransition = false := by
  simp [chipEpochTransitionAdmissible]

-- Generic-chip Work release admissibility with strict Epoch isolation.
def chipEpochWorkAdmissible (activeEpoch receiptEpoch verifierEpoch : Nat)
    (priorRetired newHg1Approved newFreezeActive verifierSynced : Bool) : Bool :=
  ((activeEpoch == 1) || (activeEpoch == 2 && priorRetired)) &&
    (receiptEpoch == activeEpoch) && (verifierEpoch == activeEpoch) &&
    newHg1Approved && newFreezeActive && verifierSynced

theorem chip_epoch_work_iff (activeEpoch receiptEpoch verifierEpoch : Nat)
    (priorRetired newHg1Approved newFreezeActive verifierSynced : Bool) :
    chipEpochWorkAdmissible activeEpoch receiptEpoch verifierEpoch
      priorRetired newHg1Approved newFreezeActive verifierSynced = true ↔
      (activeEpoch = 1 ∨ (activeEpoch = 2 ∧ priorRetired = true)) ∧
      receiptEpoch = activeEpoch ∧ verifierEpoch = activeEpoch ∧
      newHg1Approved = true ∧ newFreezeActive = true ∧ verifierSynced = true := by
  simp [chipEpochWorkAdmissible, and_assoc]

theorem cross_epoch_receipt_or_verifier_denied (activeEpoch receiptEpoch verifierEpoch : Nat)
    (priorRetired newHg1Approved newFreezeActive verifierSynced : Bool)
    (h : receiptEpoch ≠ activeEpoch ∨ verifierEpoch ≠ activeEpoch) :
    chipEpochWorkAdmissible activeEpoch receiptEpoch verifierEpoch
      priorRetired newHg1Approved newFreezeActive verifierSynced = false := by
  apply Bool.eq_false_iff.mpr
  intro accepted
  have parts := (chip_epoch_work_iff ..).mp accepted
  rcases h with hr | hv
  · exact hr parts.2.1
  · exact hv parts.2.2.1

-- Contract-derived mechanical obligation closure (distinct from Choice.Hold).
-- Numeric predicates alone can never override oracle, check, archive, scope, or contract failures.
def obligationPredicateClosed (oracleObligationPass checkPass archiveBound scopeBound
    contractIntact allConditionsMeasured allConditionsWithinLimit : Bool) : Bool :=
  oracleObligationPass && checkPass && archiveBound && scopeBound &&
    contractIntact && allConditionsMeasured && allConditionsWithinLimit

theorem obligation_predicate_closed_iff (o k a s c m w : Bool) :
    obligationPredicateClosed o k a s c m w = true ↔
      o = true ∧ k = true ∧ a = true ∧ s = true ∧ c = true ∧ m = true ∧ w = true := by
  simp [obligationPredicateClosed, and_assoc]

theorem numeric_alone_cannot_override_oracle_or_binding (o k a s c m w : Bool)
    (h : o = false ∨ k = false ∨ a = false ∨ s = false ∨ c = false) :
    obligationPredicateClosed o k a s c m w = false := by
  rcases h with h | h | h | h | h <;> simp [obligationPredicateClosed, h]

theorem contract_limit_violation_denies_closure (o k a s c m : Bool) :
    obligationPredicateClosed o k a s c m false = false := by
  simp [obligationPredicateClosed]

-- NO_NEW_FINDING alone cannot clear an existing pending/hold state.
def noNewFindingPreservesPending (priorPending newFinding mechanicalClosure : Bool) : Bool :=
  newFinding || (priorPending && !mechanicalClosure)

theorem no_new_finding_cannot_clear_pending (newFinding : Bool) :
    noNewFindingPreservesPending true newFinding false = true := by
  cases newFinding <;> decide

theorem mechanical_closure_clears_pending_when_no_new_finding :
    noNewFindingPreservesPending true false true = false := by
  decide

-- PR21-1: No obligation (even previously closed) can stay/become closed without mechanical closure.
def obligationNextOpen (newFinding mechanicalClosure : Bool) : Bool :=
  newFinding || !mechanicalClosure

theorem no_closed_without_mechanical_closure (newFinding : Bool) :
    obligationNextOpen newFinding false = true := by
  cases newFinding <;> decide

theorem obligation_next_open_false_iff (n m : Bool) :
    obligationNextOpen n m = false ↔ n = false ∧ m = true := by
  cases n <;> cases m <;> decide

end HG2
