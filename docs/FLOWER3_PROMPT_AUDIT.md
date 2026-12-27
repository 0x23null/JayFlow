# Flower3 prompt audit vs MiniSkydive

Live log: escalation stopped 33s honest partial (vs 101s spin). Model looped
click 960,89 (toolbar tool), few drags, Paint already open.

## Prompt diff (MiniSkydive prompts.py vs JayFlow engine guidance)
- MiniSkydive: in-app `circle/ellipse/stroke` commands executed client-side as
  mouse-drag shapes — model never clicks a shape tool. JayFlow brain protocol
  has drag only, so model must click ellipse tool then drag; that click loops.
- MiniSkydive: red crosshair on next screenshot marks landing point for
  calibration. JayFlow: no landing marker in frame (capture-excluded overlay).
- MiniSkydive: exactly one GUI action per step, drawing shapes streamed.
  JayFlow: hybrid chunking guidance, long accumulated guidance paragraph.
- MiniSkydive reflector: separate low-think model call, strict JSON verdict.
  JayFlow: guidance-only reflector; extra model call needs brain protocol
  change (brain is external runtime), deferred with measurement via log timing.
- Canvas crop-zoom: frame is full-desktop 1280px; crop needs brain frame
  protocol/mapping change, deferred. Grounding error source: toolbar icons
  ~20px at 1280px frame, model re-clicks same tool unsure it selected.

## Implemented
- Toolbar guard: >2 toolbar clicks (y<=140) without intervening canvas drag
  refused as feedback with part checklist hint.
- Drawing state machine guidance: PARTS checklist, mark DONE only when ink
  visible, next action = first not-DONE part.
