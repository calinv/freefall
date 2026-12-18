#![forbid(unsafe_code)]
#[cfg(target_os = "linux")]
mod app;
#[cfg(target_os = "linux")]
mod backend;
#[cfg(target_os = "linux")]
mod debug_file;
#[cfg(target_os = "linux")]
mod diagnostics;
#[cfg(target_os = "linux")]
mod platform;
#[cfg(target_os = "linux")]
mod pointer;
#[cfg(target_os = "linux")]
mod screens;
#[cfg(target_os = "linux")]
mod timeline;
#[cfg(target_os = "linux")]
mod verification;

#[cfg(target_os = "linux")]
fn main() -> eframe::Result<()> {
    use eframe::egui;
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new(verification::ARG)) {
        std::process::exit(if verification::read_once().is_ok() { 0 } else { 1 });
    }
    // The integer downsampler otherwise reduces a 2048px screen by half
    // and a 3968px dual-screen desktop by a factor of three.
    freefall_linux::pixels::set_frame_width(2048);
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_app_id("ai.freefall.app")
            .with_title("Freefall")
            .with_inner_size([1320., 820.])
            .with_min_inner_size([1024., 680.]),
        ..Default::default()
    };
    eframe::run_native(
        "Freefall",
        options,
        Box::new(|cc| Ok(Box::new(app::App::new(&cc.egui_ctx)))),
    )
}
#[cfg(not(target_os = "linux"))]
fn main() {
    eprintln!("Freefall Desktop requires Linux.");
}
