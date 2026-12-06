fn main() {
    // Declare the app's own command so tauri-build generates `allow-set-close-guard`, the single
    // permission the runtime capability grants to this launch's exact loopback origin.
    let attributes = tauri_build::Attributes::new()
        .app_manifest(tauri_build::AppManifest::new().commands(&["set_close_guard"]));
    tauri_build::try_build(attributes).expect("failed to run tauri-build");
}
