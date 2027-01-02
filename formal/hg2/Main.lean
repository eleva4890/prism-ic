import HG2
open HG2

def nameOf [Repr α] (a : α) := ((reprStr a).splitOn ".").getLast!

def vectors : Nat → List (List Bool)
  | 0 => [[]]
  | n+1 => [false, true].flatMap fun b => (vectors n).map (b :: ·)

def main : IO Unit := do
  for n in [:6] do
    for xs in vectors n do
      for a in [false, true] do
        for b in [false, true] do
          let valid := nodeValid a b xs
          let ok := releaseAll .Ship true false true a b xs
          IO.println s!"vector {n} {a} {b} {valid} {ok}"
  for c in [Choice.Ship, .NextEpoch, .Reject, .Hold, .EarlyPivot, .Unknown] do
    for r in [false, true] do
      for p in [false, true] do
        for v in [false, true] do
          let out := match evaluate c r p v with
            | none => "-"
            | some e => nameOf e
          IO.println s!"{nameOf c} {r} {p} {v} {out}"
          for current in [false, true] do
            for archive in [false, true] do
              for tests in [false, true] do
                for lvs in [false, true] do
                  IO.println s!"preflight {current} {archive} {tests} {lvs} {release c r p v current archive tests lvs}"
  for f in [false, true] do
    for w in [false, true] do
      for a in [false, true] do
        for i in [false, true] do
          let (work, budget, integrated) := gates f w a i
          for clear in [false, true] do
            let result := tapeout integrated clear
            IO.println s!"gates {f} {w} {a} {i} {clear} {work} {budget} {integrated} {result}"
  for n in [:7] do
    for xs in vectors n do
      for current in [false, true] do
        for verdict in ["PASS", "WARN", "VETO", "UNKNOWN"] do
          for absent in ["Fail", "Unverified"] do
            let risks := xs.map fun x => if x then "Pass" else absent
            IO.println s!"coverage {n} {current} {verdict} {absent} {clearance current verdict risks}"
  for g in [1, 9007199254740991] do
    for m in [1, 9007199254740991] do
      for l in [false, true] do
        for s in [false, true] do
          for b in [false, true] do
            for x in [false, true] do
              for assigned in [false, true] do
                IO.println s!"ci {g} {m} {l} {s} {b} {x} {assigned} {ciFresh g m l s b x assigned}"
  for r in [false, true] do
    for a in ["ttsky26e", "ttsky27a", "ttsky99z", "ttsky99y"] do
      for s in ["ttsky26e", "ttsky27a", "ttsky99z", "ttsky99y"] do
        IO.println s!"profile {r} {a} {s} {productionProfile r a s}"
  for failed in [false, true] do
    for worst in [0, 1, 2, 9007199254740991, 9007199254740992] do
      for cap in [0, 1, 2, 9007199254740991, 9007199254740992] do
        IO.println s!"violation {failed} {worst} {cap} {violation failed worst cap}"
  let approved : Scope := ("head", "freeze", "scope")
  let states : List Scope := (vectors 3).map fun bits =>
    (if bits[0]! then "head" else "other", if bits[1]! then "freeze" else "other",
     if bits[2]! then "scope" else "other")
  for a in states do
    for b in states do
      for c in states do
        for d in states do
          for e in states do
            let bound := sameScope approved [a, b, c, d, e]
            IO.println s!"binding {release .Ship true false true bound true true true}"
  for c in [1, 2, 3] do
    for o in [1, 2, 3] do
      for bits in vectors 4 do
        let ok := freshGeneration c o bits[0]! bits[1]! bits[2]! bits[3]!
        IO.println s!"epoch {c} {o} {bits[0]!} {bits[1]!} {bits[2]!} {bits[3]!} {ok}"
  for fe in [1, 2, 3] do
    for te in [1, 2, 3] do
      for bits in vectors 4 do
        let ok := chipEpochTransitionAdmissible fe te bits[0]! bits[1]! bits[2]! bits[3]!
        IO.println s!"chip_tr {fe} {te} {bits[0]!} {bits[1]!} {bits[2]!} {bits[3]!} {ok}"
  for ae in [1, 2, 3] do
    for re in [1, 2, 3] do
      for ve in [1, 2, 3] do
        for bits in vectors 4 do
          let ok := chipEpochWorkAdmissible ae re ve bits[0]! bits[1]! bits[2]! bits[3]!
          IO.println s!"chip_wk {ae} {re} {ve} {bits[0]!} {bits[1]!} {bits[2]!} {bits[3]!} {ok}"
  for bits in vectors 7 do
    let ok := obligationPredicateClosed bits[0]! bits[1]! bits[2]! bits[3]! bits[4]! bits[5]! bits[6]!
    IO.println s!"obl_pred {bits[0]!} {bits[1]!} {bits[2]!} {bits[3]!} {bits[4]!} {bits[5]!} {bits[6]!} {ok}"
  for bits in vectors 3 do
    let ok := noNewFindingPreservesPending bits[0]! bits[1]! bits[2]!
    IO.println s!"nnf_hold {bits[0]!} {bits[1]!} {bits[2]!} {ok}"
  for bits in vectors 2 do
    let ok := obligationNextOpen bits[0]! bits[1]!
    IO.println s!"obl_open {bits[0]!} {bits[1]!} {ok}"
