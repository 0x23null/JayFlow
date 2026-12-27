//! Frame pixels to global points, and a parsed line to the OS-neutral events
//! an input backend posts. Dry-run reports these as `observed.planned`.

use std::fmt;

use crate::lines::{Button, Line};

/// How the pixels of one frame map to global points.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Mapping {
    /// Area the frame shows, `[x, y, w, h]` in global points.
    pub region: [f64; 4],
    /// `[width, height]` of the frame in pixels.
    pub frame: [u32; 2],
}

impl Mapping {
    pub fn to_global(&self, px: i64, py: i64) -> Result<(f64, f64), String> {
        let [w, h] = self.frame;
        if px < 0 || py < 0 || px >= w as i64 || py >= h as i64 {
            return Err("bad_command: point outside the frame".into());
        }
        let sx = self.region[2] / w as f64;
        let sy = self.region[3] / h as f64;
        Ok((
            self.region[0] + (px as f64 + 0.5) * sx,
            self.region[1] + (py as f64 + 0.5) * sy,
        ))
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum PlannedEvent {
    MouseMove {
        x: f64,
        y: f64,
    },
    MouseDown {
        button: Button,
    },
    MouseUp {
        button: Button,
    },
    /// Wheel lines, positive up and left (CGEvent's sign, as the macOS
    /// client and the Python planner): `plan` turns the protocol's screenshot
    /// pixels (DY > 0 down, DX > 0 right) into these with [`scroll_lines`].
    Scroll {
        dx: i64,
        dy: i64,
    },
    KeyDown {
        key: String,
    },
    KeyUp {
        key: String,
    },
    /// Text typed as Unicode (no clipboard, no layout dependence).
    Unicode {
        text: String,
    },
    Sleep {
        ms: u64,
    },
}

impl fmt::Display for PlannedEvent {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let b = |b: &Button| match b {
            Button::Left => "left",
            Button::Right => "right",
            Button::Middle => "middle",
        };
        match self {
            PlannedEvent::MouseMove { x, y } => write!(f, "mouse_move {x:.1} {y:.1}"),
            PlannedEvent::MouseDown { button } => write!(f, "mouse_down {}", b(button)),
            PlannedEvent::MouseUp { button } => write!(f, "mouse_up {}", b(button)),
            PlannedEvent::Scroll { dx, dy } => write!(f, "scroll {dx} {dy}"),
            PlannedEvent::KeyDown { key } => write!(f, "key_down {key}"),
            PlannedEvent::KeyUp { key } => write!(f, "key_up {key}"),
            PlannedEvent::Unicode { text } => write!(f, "unicode {} chars", text.chars().count()),
            PlannedEvent::Sleep { ms } => write!(f, "sleep {ms}"),
        }
    }
}

/// What the agent holds down after the events it posted (drive mode): keys
/// pressed and not released (`hold control`), and mouse buttons. Input
/// backends keep one, leave these out of the "user holds a modifier" check,
/// and let go of all of them on Esc twice, takeover, a failed post and exit.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Held {
    keys: Vec<String>,
    buttons: Vec<Button>,
    /// Where the last posted move went, and where the first held button went
    /// down (global points): a stop lets go there.
    pointer: Option<(f64, f64)>,
    pressed_at: Option<(f64, f64)>,
}

/// `hold mouse right` parses to the key `mouse_right`: that button.
pub fn mouse_button(key: &str) -> Option<Button> {
    match key {
        "mouse_left" => Some(Button::Left),
        "mouse_right" => Some(Button::Right),
        "mouse_middle" => Some(Button::Middle),
        _ => None,
    }
}

fn button_name(b: Button) -> &'static str {
    match b {
        Button::Left => "mouse_left",
        Button::Right => "mouse_right",
        Button::Middle => "mouse_middle",
    }
}

impl Held {
    /// One event that went out (all of its OS records were accepted).
    pub fn apply(&mut self, e: &PlannedEvent) {
        match e {
            PlannedEvent::KeyDown { key } if !self.keys.contains(key) => self.keys.push(key.clone()),
            PlannedEvent::KeyUp { key } => self.keys.retain(|k| k != key),
            PlannedEvent::MouseMove { x, y } => self.pointer = Some((*x, *y)),
            PlannedEvent::MouseDown { button } if !self.buttons.contains(button) => {
                if self.buttons.is_empty() {
                    self.pressed_at = self.pointer;
                }
                self.buttons.push(*button)
            }
            PlannedEvent::MouseUp { button } => {
                self.buttons.retain(|b| b != button);
                if self.buttons.is_empty() {
                    self.pressed_at = None;
                }
            }
            _ => {}
        }
    }
    pub fn is_empty(&self) -> bool {
        self.keys.is_empty() && self.buttons.is_empty()
    }
    pub fn keys(&self) -> &[String] {
        &self.keys
    }
    /// Names for `computer.input.nack` `released` and `client.state` `held`
    /// (the macOS client's names: keys, then mouse_left and friends).
    pub fn names(&self) -> Vec<String> {
        self.keys
            .iter()
            .cloned()
            .chain(self.buttons.iter().map(|b| button_name(*b).to_string()))
            .collect()
    }
    /// Events that let go of everything: buttons up first, then keys up in
    /// the reverse order they went down.
    pub fn release_events(&self) -> Vec<PlannedEvent> {
        self.buttons
            .iter()
            .map(|b| PlannedEvent::MouseUp { button: *b })
            .chain(self.keys.iter().rev().map(|k| PlannedEvent::KeyUp { key: k.clone() }))
            .collect()
    }
    /// What a stop (Esc twice, takeover, a failed post, exit) lets go with:
    /// a held button first moves back to where it went down, since a button
    /// fires where it is released, then everything goes up as in
    /// `release_events`. A `release all` line uses `release_events`: it ends
    /// a drag where the pointer is.
    pub fn let_go_events(&self) -> Vec<PlannedEvent> {
        let back = match self.pressed_at {
            Some((x, y)) if !self.buttons.is_empty() => Some(PlannedEvent::MouseMove { x, y }),
            _ => None,
        };
        back.into_iter().chain(self.release_events()).collect()
    }
    pub fn clear(&mut self) {
        self.keys.clear();
        self.buttons.clear();
        self.pressed_at = None;
    }
}

/// Screenshot pixels per scroll line: the macOS client's
/// `EventPlan.scrollPxPerLine` and the Python planner's `SCROLL_PX_PER_LINE`.
pub const SCROLL_PX_PER_LINE: i64 = 40;
/// Lines per wheel notch (detent): the brain's `NOTCH_PX` of 120 px is three
/// lines of 40 px, and Windows and the X11 toolkits scroll three lines a notch.
pub const LINES_PER_NOTCH: i64 = 3;

/// Wheel lines for a scroll of `pixels` screenshot pixels, the planners' rule:
/// `-round(pixels / 40)` with Python's half-to-even rounding, and one line the
/// right way for any small non-zero distance. Positive lines move up or left.
pub fn scroll_lines(pixels: i64) -> i64 {
    let lines = (pixels as f64 / SCROLL_PX_PER_LINE as f64).round_ties_even() as i64;
    if lines == 0 { -pixels.signum() } else { -lines }
}

/// True when a line translates screenshot pixels through a frame mapping.
/// Keyboard-only and wait lines never read frame coordinates.
pub fn needs_mapping(line: &Line) -> bool {
    matches!(
        line,
        Line::Move { .. } | Line::Click { .. } | Line::Double { .. } | Line::Drag { .. } | Line::Scroll { .. }
    )
}

/// Plan a coordinate-free line without requiring a retained screenshot frame.
pub fn plan_unmapped(line: &Line) -> Result<Vec<PlannedEvent>, String> {
    if needs_mapping(line) {
        return Err("no_frame_mapping".into());
    }
    const UNUSED: Mapping = Mapping {
        region: [0.0, 0.0, 1.0, 1.0],
        frame: [1, 1],
    };
    plan(line, &UNUSED)
}
/// A drag is a path, not a teleport: canvas apps (Paint and friends) sample
/// pointer movement while the button is down, and one instantaneous jump in a
/// single input batch can leave no ink at all. Interpolate the path into
/// steps of at most this many global points, paced like a hand.
pub const DRAG_STEP_POINTS: f64 = 18.0;
/// Pause between interpolated drag steps.
pub const DRAG_STEP_MS: u64 = 8;
/// Longest interpolated drag, in steps (a full-screen stroke stays < ~1.3 s).
pub const DRAG_MAX_STEPS: usize = 160;
/// Button dwell for a click: down and up in the same instant is missed by
/// some apps; a short hold reads as a deliberate press.
pub const CLICK_DWELL_MS: u64 = 35;
/// Gap between the two presses of a double click.
pub const DOUBLE_GAP_MS: u64 = 90;

fn drag_events(map: &Mapping, x1: i64, y1: i64, x2: i64, y2: i64) -> Result<Vec<PlannedEvent>, String> {
    use PlannedEvent::*;
    let (sx, sy) = map.to_global(x1, y1)?;
    let (ex, ey) = map.to_global(x2, y2)?;
    let dist = (ex - sx).hypot(ey - sy);
    let steps = ((dist / DRAG_STEP_POINTS).ceil() as usize).clamp(1, DRAG_MAX_STEPS);
    let mut events = vec![
        MouseMove { x: sx, y: sy },
        MouseDown { button: Button::Left },
        Sleep { ms: 25 },
    ];
    for i in 1..=steps {
        let t = i as f64 / steps as f64;
        events.push(MouseMove {
            x: sx + (ex - sx) * t,
            y: sy + (ey - sy) * t,
        });
        if i < steps {
            events.push(Sleep { ms: DRAG_STEP_MS });
        }
    }
    events.push(Sleep { ms: 15 });
    events.push(MouseUp { button: Button::Left });
    Ok(events)
}

/// Paced freehand path through frame-pixel points (MiniSkydive shape
/// verbs): button down at the first point, interpolated moves, up at the
/// last. No toolbar/shape-tool click needed in the target app.
pub const SHAPE_STEP_POINTS: f64 = 10.0;
pub const SHAPE_STEP_MS: u64 = 12;

pub fn path_events(map: &Mapping, points: &[(i64, i64)]) -> Result<Vec<PlannedEvent>, String> {
    use PlannedEvent::*;
    if points.len() < 2 {
        return Err("bad_command: shape needs at least 2 points".into());
    }
    let global: Vec<(f64, f64)> = points
        .iter()
        .map(|(x, y)| map.to_global(*x, *y))
        .collect::<Result<_, _>>()?;
    let mut events = vec![
        MouseMove {
            x: global[0].0,
            y: global[0].1,
        },
        MouseDown { button: Button::Left },
        Sleep { ms: 25 },
    ];
    let mut budget = DRAG_MAX_STEPS * 4;
    for w in global.windows(2) {
        let (sx, sy) = w[0];
        let (ex, ey) = w[1];
        let dist = (ex - sx).hypot(ey - sy);
        let steps = ((dist / SHAPE_STEP_POINTS).ceil() as usize)
            .clamp(1, DRAG_MAX_STEPS)
            .min(budget.max(1));
        budget = budget.saturating_sub(steps);
        for i in 1..=steps {
            let t = i as f64 / steps as f64;
            events.push(MouseMove {
                x: sx + (ex - sx) * t,
                y: sy + (ey - sy) * t,
            });
            events.push(Sleep { ms: SHAPE_STEP_MS });
        }
    }
    events.push(Sleep { ms: 15 });
    events.push(MouseUp { button: Button::Left });
    Ok(events)
}

/// Events for a pixel line. Element lines go through accessibility instead.
pub fn plan(line: &Line, map: &Mapping) -> Result<Vec<PlannedEvent>, String> {
    use PlannedEvent::*;
    let at = |x, y| map.to_global(x, y).map(|(x, y)| MouseMove { x, y });
    let click = |button: Button, n: u32| {
        (0..n).flat_map(move |i| {
            let gap = if i + 1 < n { DOUBLE_GAP_MS } else { 0 };
            [
                MouseDown { button },
                Sleep { ms: CLICK_DWELL_MS },
                MouseUp { button },
                Sleep { ms: gap },
            ]
            .into_iter()
            .filter(move |e| !matches!(e, Sleep { ms: 0 }))
        })
    };
    Ok(match line {
        Line::Move { x, y } => vec![at(*x, *y)?],
        Line::Click { x, y, button, count } => std::iter::once(at(*x, *y)?).chain(click(*button, *count)).collect(),
        Line::Double { x, y } => std::iter::once(at(*x, *y)?).chain(click(Button::Left, 2)).collect(),
        Line::Drag { x1, y1, x2, y2 } => drag_events(map, *x1, *y1, *x2, *y2)?,
        Line::Scroll { x, y, dx, dy } => vec![
            at(*x, *y)?,
            Scroll {
                dx: scroll_lines(*dx),
                dy: scroll_lines(*dy),
            },
        ],
        Line::Type { text } => vec![Unicode { text: text.clone() }],
        Line::Press { keys } => keys
            .iter()
            .map(|k| KeyDown { key: k.clone() })
            .chain(keys.iter().rev().map(|k| KeyUp { key: k.clone() }))
            .collect(),
        Line::Hold { key } => vec![match mouse_button(key) {
            Some(button) => MouseDown { button },
            None => KeyDown { key: key.clone() },
        }],
        // `release all` lets go of what the input backend holds (session).
        Line::Release { key } if key == "all" => vec![],
        Line::Release { key } => vec![match mouse_button(key) {
            Some(button) => MouseUp { button },
            None => KeyUp { key: key.clone() },
        }],
        Line::Wait { ms } => vec![Sleep { ms: *ms }],
        Line::PressElement { .. }
        | Line::TypeElement { .. }
        | Line::FocusElement { .. }
        | Line::Open { .. }
        | Line::NoInput { .. } => vec![],
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::lines::parse;

    const MAP: Mapping = Mapping {
        region: [100.0, 50.0, 640.0, 400.0],
        frame: [1280, 800],
    };
    #[test]
    fn coordinate_free_lines_can_be_planned_without_a_frame() {
        for line in [
            r#"type "hello""#,
            "press win",
            "hold control",
            "release control",
            "wait 10",
        ] {
            let parsed = parse(line).unwrap();
            assert!(!needs_mapping(&parsed), "{line}");
            assert!(plan_unmapped(&parsed).is_ok(), "{line}");
        }
        for line in ["move 1 2", "click 1 2", "double 1 2", "scroll 1 2 0 10"] {
            let parsed = parse(line).unwrap();
            assert!(needs_mapping(&parsed), "{line}");
            assert_eq!(plan_unmapped(&parsed).unwrap_err(), "no_frame_mapping");
        }
    }

    #[test]
    fn maps_frame_pixels_into_the_region() {
        assert_eq!(MAP.to_global(0, 0).unwrap(), (100.25, 50.25));
        assert_eq!(MAP.to_global(1279, 799).unwrap(), (739.75, 449.75));
        assert!(MAP.to_global(1280, 0).is_err());
        assert!(MAP.to_global(-1, 0).is_err());
    }

    #[test]
    fn a_stop_lets_go_where_the_button_went_down() {
        let mut h = Held::default();
        for line in ["move 10 72", "hold mouse", "move 70 74"] {
            for e in plan(&parse(line).unwrap(), &MAP).unwrap() {
                h.apply(&e);
            }
        }
        let back = MAP.to_global(10, 72).unwrap();
        assert_eq!(
            h.let_go_events(),
            [
                PlannedEvent::MouseMove { x: back.0, y: back.1 },
                PlannedEvent::MouseUp { button: Button::Left }
            ]
        );
        // A `release all` line ends the drag where the pointer is.
        assert_eq!(h.release_events(), [PlannedEvent::MouseUp { button: Button::Left }]);
        h.apply(&PlannedEvent::MouseUp { button: Button::Left });
        assert!(h.let_go_events().is_empty());
    }

    #[test]
    fn scroll_pixels_become_signed_lines_like_the_other_planners() {
        // Public #322: the protocol's DX/DY are screenshot pixels (DY > 0
        // down), and every client wants wheel lines, positive up and left.
        for (dx, dy, lines_x, lines_y) in [
            (0, 360, 0, -9), // "scroll down": three notches of 120 px
            (120, -5, -3, 1),
            (-1, 0, 1, 0),
            (59, -60, -1, 2),
            (100, -100, -2, 2), // half lines round to even, as in the Python planner
        ] {
            let line = Line::Scroll { x: 0, y: 0, dx, dy };
            assert_eq!(
                plan(&line, &MAP).unwrap(),
                [
                    PlannedEvent::MouseMove { x: 100.25, y: 50.25 },
                    PlannedEvent::Scroll {
                        dx: lines_x,
                        dy: lines_y
                    },
                ]
            );
        }
        // The frame scale does not change the distance: lines, not pixels.
        assert_eq!(scroll_lines(0), 0);
        assert!(scroll_lines(i64::MIN) > 0);
        assert!(scroll_lines(i64::MAX) < 0);
    }

    #[test]
    fn plans_clicks_combos_and_text() {
        let click = plan(&parse("click 640 360").unwrap(), &MAP).unwrap();
        assert_eq!(
            click.iter().map(ToString::to_string).collect::<Vec<_>>(),
            ["mouse_move 420.2 230.2", "mouse_down left", "sleep 35", "mouse_up left"]
        );
        let combo = plan(&parse("press cmd+shift+t").unwrap(), &MAP).unwrap();
        assert_eq!(
            combo.iter().map(ToString::to_string).collect::<Vec<_>>(),
            [
                "key_down cmd",
                "key_down shift",
                "key_down t",
                "key_up t",
                "key_up shift",
                "key_up cmd"
            ]
        );
        // The plan never carries typed text into logs, only its length.
        let typed = plan(&parse(r#"type "secret words""#).unwrap(), &MAP).unwrap();
        assert_eq!(typed[0].to_string(), "unicode 12 chars");
        assert!(plan(&parse("click 5000 5").unwrap(), &MAP).is_err());
    }

    #[test]
    fn a_drag_is_an_interpolated_paced_path_not_a_teleport() {
        // Canvas apps sample pointer movement while the button is down; a
        // single jump in one batch can leave no ink (Paint). The plan must
        // walk the path in small paced steps and end exactly on target.
        let events = plan(&parse("drag 100 100 1100 600").unwrap(), &MAP).unwrap();
        let moves: Vec<(f64, f64)> = events
            .iter()
            .filter_map(|e| match e {
                PlannedEvent::MouseMove { x, y } => Some((*x, *y)),
                _ => None,
            })
            .collect();
        assert!(moves.len() > 10, "interpolated steps, got {}", moves.len());
        for pair in moves.windows(2) {
            let step = (pair[1].0 - pair[0].0).hypot(pair[1].1 - pair[0].1);
            assert!(step <= DRAG_STEP_POINTS + 0.01, "step {step} too large");
        }
        assert_eq!(moves.first().copied(), Some(MAP.to_global(100, 100).unwrap()));
        assert_eq!(moves.last().copied(), Some(MAP.to_global(1100, 600).unwrap()));
        let sleeps = events
            .iter()
            .filter(|e| matches!(e, PlannedEvent::Sleep { .. }))
            .count();
        assert!(sleeps >= moves.len() - 1, "paced between steps");
        assert!(matches!(events[1], PlannedEvent::MouseDown { .. }));
        assert!(matches!(events.last(), Some(PlannedEvent::MouseUp { .. })));
        // A short drag stays short: one step, no invented path.
        let short = plan(&parse("drag 100 100 104 102").unwrap(), &MAP).unwrap();
        let short_moves = short
            .iter()
            .filter(|e| matches!(e, PlannedEvent::MouseMove { .. }))
            .count();
        assert_eq!(short_moves, 2);
    }

    #[test]
    fn held_tracks_holds_and_releases_in_reverse() {
        let mut h = Held::default();
        for line in [
            "hold control",
            "hold shift",
            "press a",
            "hold mouse",
            "hold mouse right",
            "release mouse right",
        ] {
            for e in plan(&parse(line).unwrap(), &MAP).unwrap() {
                h.apply(&e);
            }
        }
        assert_eq!(h.names(), ["control", "shift", "mouse_left"]);
        assert!(
            plan(&parse("release all").unwrap(), &MAP).unwrap().is_empty(),
            "the session releases all"
        );
        assert_eq!(
            h.release_events(),
            vec![
                PlannedEvent::MouseUp { button: Button::Left },
                PlannedEvent::KeyUp { key: "shift".into() },
                PlannedEvent::KeyUp { key: "control".into() },
            ]
        );
        h.apply(&PlannedEvent::KeyUp { key: "control".into() });
        assert_eq!(h.keys(), ["shift"]);
        h.clear();
        assert!(h.is_empty() && h.release_events().is_empty());
    }

    /// `client.state` reports held keys to the brain, whose gate reads them
    /// by its own key names (control, option, cmd): a key held under another
    /// spelling is reported under that name, and released under any spelling.
    #[test]
    fn held_keys_carry_the_names_the_brain_reads() {
        let mut h = Held::default();
        let run = |h: &mut Held, lines: &[&str]| {
            for line in lines {
                for e in plan(&parse(line).unwrap(), &MAP).unwrap() {
                    h.apply(&e);
                }
            }
        };
        run(&mut h, &["hold ctrl", "hold alt", "hold win"]);
        assert_eq!(h.names(), ["control", "option", "cmd"]);
        run(&mut h, &["release control", "release opt", "release command"]);
        assert!(h.is_empty(), "still held: {:?}", h.names());
    }
}
