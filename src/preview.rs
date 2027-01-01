// Pure software rasterizer for a headless egui screenshot. Never opens a display.
// Used on the cloud computer to validate the layout with the real App code.
use super::{App, egui};
use std::{
    collections::HashMap,
    io::{self, Write},
};
const W: usize = 760;
const H: usize = 300;
struct Tex {
    size: [usize; 2],
    pixels: Vec<egui::Color32>,
}
pub fn render(path: &str) -> io::Result<()> {
    let ctx = egui::Context::default();
    let mut app = App::new(&ctx, true);
    std::thread::sleep(std::time::Duration::from_millis(2100));
    let variant = std::env::var("JAYFLOW_PREVIEW_STATE").unwrap_or_default();
    let (width, height) = match variant.as_str() {
        "pill" => (400., 58.),
        "idle" => (760., 58.),
        "running" => (470., 190.),
        "bubble" | "retry" => (400., 238.),
        _ => (W as f32, H as f32),
    };
    let input = || egui::RawInput {
        screen_rect: Some(egui::Rect::from_min_size(
            egui::Pos2::ZERO,
            egui::vec2(width, height),
        )),
        ..Default::default()
    };
    let mut textures: HashMap<egui::TextureId, Tex> = HashMap::new();
    let output = ctx.run(input(), |ctx| app.render(ctx));
    assert!(
        app.job.is_none() && !app.error && app.status == super::completion_label(true),
        "demo work did not finish"
    );
    update(&mut textures, output.textures_delta);
    if variant == "pill" || variant == "idle" {
        app.collapsed = variant == "pill";
        app.settings.demo = false;
        app.prompt.clear();
        app.answer.clear();
        app.log.clear();
        app.duration = None;
        app.status = "Sẵn sàng".into();
        app.error = false;
        app.focus_prompt = false;
    }
    if variant == "bubble" {
        app.collapsed = true;
        app.settings.demo = false;
        app.status = "Đã kết thúc tác vụ".into();
        app.answer =
            "Mình đã mở Notepad và nhập văn bản. Bạn có thể kiểm tra kết quả trên màn hình.".into();
    }
    let (_tx, rx) = std::sync::mpsc::channel();
    if variant == "running" {
        app.collapsed = true;
        app.answer.clear();
        app.job = Some(super::Job {
            rx,
            cancel: Default::default(),
        });
        app.status = "Đang chờ cấp quyền điều khiển ứng dụng trên màn hình chính".into();
        app.since = Some(std::time::Instant::now());
    }
    if variant == "retry" {
        app.collapsed = true;
        app.settings.demo = false;
        app.status = "Không thực hiện được".into();
        app.answer = "Không thể xác minh cửa sổ ứng dụng riêng. Mở ứng dụng, kiểm tra tên trong Cài đặt rồi thử lại. JayFlow chưa chia sẻ màn hình.".into();
        app.error = true;
    }
    // A second layout pass settles the scroll region.
    let output = ctx.run(input(), |ctx| app.render(ctx));
    update(&mut textures, output.textures_delta);
    let mut pixels = vec![[12u8, 16, 25]; W * H];
    let shapes = ctx.tessellate(output.shapes, output.pixels_per_point);
    assert!(!shapes.is_empty(), "no UI geometry");
    for prim in shapes {
        if let egui::epaint::Primitive::Mesh(mesh) = prim.primitive {
            let Some(tex) = textures.get(&mesh.texture_id) else {
                continue;
            };
            for t in mesh.indices.chunks_exact(3) {
                let [a, b, c] = [
                    mesh.vertices[t[0] as usize],
                    mesh.vertices[t[1] as usize],
                    mesh.vertices[t[2] as usize],
                ];
                let min_x = a
                    .pos
                    .x
                    .min(b.pos.x)
                    .min(c.pos.x)
                    .max(prim.clip_rect.min.x)
                    .max(0.)
                    .floor() as usize;
                let max_x = a
                    .pos
                    .x
                    .max(b.pos.x)
                    .max(c.pos.x)
                    .min(prim.clip_rect.max.x)
                    .min(W as f32)
                    .ceil() as usize;
                let min_y = a
                    .pos
                    .y
                    .min(b.pos.y)
                    .min(c.pos.y)
                    .max(prim.clip_rect.min.y)
                    .max(0.)
                    .floor() as usize;
                let max_y = a
                    .pos
                    .y
                    .max(b.pos.y)
                    .max(c.pos.y)
                    .min(prim.clip_rect.max.y)
                    .min(H as f32)
                    .ceil() as usize;
                let area = cross(b.pos - a.pos, c.pos - a.pos);
                if area.abs() < 1e-6 {
                    continue;
                }
                for y in min_y..max_y.min(H) {
                    for x in min_x..max_x.min(W) {
                        let p = egui::pos2(x as f32 + 0.5, y as f32 + 0.5);
                        let wa = cross(b.pos - p, c.pos - p) / area;
                        let wb = cross(c.pos - p, a.pos - p) / area;
                        let wc = 1. - wa - wb;
                        if wa < 0. || wb < 0. || wc < 0. {
                            continue;
                        }
                        let uvx = a.uv.x * wa + b.uv.x * wb + c.uv.x * wc;
                        let uvy = a.uv.y * wa + b.uv.y * wb + c.uv.y * wc;
                        let xx = ((uvx * tex.size[0] as f32) as usize).min(tex.size[0] - 1);
                        let yy = ((uvy * tex.size[1] as f32) as usize).min(tex.size[1] - 1);
                        let tc = tex.pixels[yy * tex.size[0] + xx].to_array();
                        let ca = a.color.to_array();
                        let cb = b.color.to_array();
                        let cc = c.color.to_array();
                        let src = std::array::from_fn::<_, 4, _>(|i| {
                            (ca[i] as f32 * wa + cb[i] as f32 * wb + cc[i] as f32 * wc)
                                * tc[i] as f32
                                / 255.
                        });
                        let dst = &mut pixels[y * W + x];
                        for i in 0..3 {
                            dst[i] = (src[i] + dst[i] as f32 * (1. - src[3] / 255.)).clamp(0., 255.)
                                as u8;
                        }
                    }
                }
            }
        }
    }
    let mut f = std::fs::File::create(path)?;
    write!(f, "P6\n{W} {H}\n255\n")?;
    for px in pixels {
        f.write_all(&px)?
    }
    Ok(())
}
fn cross(a: egui::Vec2, b: egui::Vec2) -> f32 {
    a.x * b.y - a.y * b.x
}
fn update(textures: &mut HashMap<egui::TextureId, Tex>, delta: egui::TexturesDelta) {
    for (id, d) in delta.set {
        let size = d.image.size();
        let pixels = match d.image {
            egui::ImageData::Color(i) => i.pixels.clone(),
            egui::ImageData::Font(i) => i.srgba_pixels(None).collect(),
        };
        if let Some([x, y]) = d.pos {
            if let Some(t) = textures.get_mut(&id) {
                for row in 0..size[1] {
                    let start = (y + row) * t.size[0] + x;
                    let from = row * size[0];
                    if start + size[0] <= t.pixels.len() {
                        t.pixels[start..start + size[0]]
                            .copy_from_slice(&pixels[from..from + size[0]])
                    }
                }
            }
        } else {
            textures.insert(id, Tex { size, pixels });
        }
    }
}
