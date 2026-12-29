use tauri::{
    AppHandle, Manager, WebviewWindow,
    menu::MenuBuilder,
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};

const TRAY: &str = "hkb";

fn restore(app: &AppHandle) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    if window.show().is_err() {
        return;
    }
    if window.is_minimized().unwrap_or(false) {
        let _ = window.unminimize();
    }
    let _ = window.set_focus();
    if let Some(tray) = app.tray_by_id(TRAY) {
        let _ = tray.set_visible(false);
    }
}

#[tauri::command]
pub fn minimize_to_tray(window: WebviewWindow, english: bool) -> tauri::Result<()> {
    let app = window.app_handle();
    let (open, quit) = if english {
        ("Open HKB", "Exit HKB")
    } else {
        ("打开 HKB", "退出 HKB")
    };
    let menu = MenuBuilder::new(app)
        .text("tray-open", open)
        .separator()
        .text("tray-exit", quit)
        .build()?;

    // Language changes reload the webview, but the native icon and handlers survive.
    let tray = if let Some(tray) = app.tray_by_id(TRAY) {
        tray.set_menu(Some(menu))?;
        tray.set_visible(true)?;
        tray
    } else {
        let icon = app
            .default_window_icon()
            .ok_or_else(|| std::io::Error::new(std::io::ErrorKind::NotFound, "Missing HKB icon"))?;
        TrayIconBuilder::with_id(TRAY)
            .icon(icon.clone())
            .tooltip("Hetero KB")
            .menu(&menu)
            .show_menu_on_left_click(false)
            .on_menu_event(|app, event| match event.id.as_ref() {
                "tray-open" => restore(app),
                "tray-exit" => app.exit(0),
                _ => {}
            })
            .on_tray_icon_event(|tray, event| {
                if matches!(
                    event,
                    TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    }
                ) {
                    restore(tray.app_handle());
                }
            })
            .build(app)?
    };
    if let Err(error) = window.hide() {
        let _ = tray.set_visible(false);
        return Err(error);
    }
    Ok(())
}
