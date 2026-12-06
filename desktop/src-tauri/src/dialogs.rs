//! Native dialogs and the close decision.
//!
//! `tauri-plugin-dialog` 2.8.2 rewrites the raw `rfd::MessageDialogResult::Cancel` into
//! `Custom(<cancel label>)`, which destroys the distinction between "the user dismissed the dialog"
//! (X / Esc) and "the user pressed the destructive button" (E013 in the native review). This module
//! therefore talks to the already locked rfd version directly, whose Windows backend keeps that
//! distinction:
//!
//!   * custom first button  -> `Custom(<first label>)`   (and it is the default button)
//!   * custom second button -> `Custom(<second label>)`
//!   * X / Esc              -> `Cancel` (raw)
//!
//! Close discoverability (A4/U04): the **first** close request already shows the full choice —
//! 「返回编辑」(default, also reached by X / Esc / dismissing) or 「退出应用」(explicit only).
//! The old three-second double-close escape hatch is gone: no hidden second gesture is required,
//! and nothing but the explicit exit label may end the session.

use rfd::{MessageButtons, MessageDialog, MessageDialogResult, MessageLevel};

/// Label of the default (safe) action: return to the editor and keep the window.
pub const RETURN_LABEL: &str = "返回编辑";
/// Label of the destructive action; only this label may end the session.
pub const EXIT_LABEL: &str = "退出应用";

/// What the close request should do after the confirmation dialog returned.
#[derive(Debug, PartialEq, Eq)]
pub enum CloseChoice {
    /// The user explicitly asked to quit.
    Exit,
    /// Default: keep the window (button dismissed, cancelled, or closed with X / Esc).
    ReturnToEdit,
}

/// Pure mapping from a raw dialog result to the close decision, so it can be unit tested without
/// showing a dialog (narrow Rust mapping check).
pub fn close_decision(result: &MessageDialogResult) -> CloseChoice {
    match result {
        MessageDialogResult::Custom(label) if label == EXIT_LABEL => CloseChoice::Exit,
        _ => CloseChoice::ReturnToEdit,
    }
}

/// Bound and sanitise the page's unsaved-content report before it reaches a native dialog.
/// Control characters are dropped (no newline injection into the dialog body) and the result is
/// capped so a misbehaving page cannot flood the dialog.
pub fn bounded_detail(raw: &str) -> String {
    const MAX_CHARS: usize = 240;
    let cleaned: String = raw.chars().filter(|c| !c.is_control()).collect();
    cleaned.trim().chars().take(MAX_CHARS).collect()
}

/// The honest first-close message: both paths spelled out, saved drafts distinguished from
/// unsaved input (no overclaiming), and X / Esc explicitly stated as "return to edit", not exit.
pub fn close_notice_message(detail: &str) -> String {
    let head = if detail.trim().is_empty() {
        "有未完成的编辑或预览。".to_string()
    } else {
        format!("当前状态：{}\n", detail.trim())
    };
    format!(
        "{head}\n\
         「返回编辑」回到应用继续处理。已保存到本机的草稿不会丢失，重新打开时可以恢复。\n\
         「退出应用」结束本次使用。尚未保存到本机的输入会退出后丢失；结果未知的操作重启后仍需按请求身份核对。\n\n\
         按 X 或 Esc 也会返回编辑，不会退出。"
    )
}

/// First-close confirmation with both choices visible. Returns true only for the labelled
/// destructive button; X / Esc / dismissing / the default button all return to the editor.
pub fn confirm_exit(title: &str, message: &str) -> bool {
    let result = MessageDialog::new()
        .set_title(title)
        .set_description(message)
        .set_level(MessageLevel::Warning)
        // The return-to-edit action comes first on purpose: TaskDialog makes the first button the
        // default, and closing the dialog (X / Esc) yields the raw `Cancel` result — both keep the
        // session alive. Ending the session requires the explicit `Custom(EXIT_LABEL)` result.
        .set_buttons(MessageButtons::OkCancelCustom(
            RETURN_LABEL.to_string(),
            EXIT_LABEL.to_string(),
        ))
        .show();
    close_decision(&result) == CloseChoice::Exit
}

/// Error notice with a single button (startup failures, backend stopped mid-session).
pub fn error(title: &str, message: &str) {
    MessageDialog::new()
        .set_title(title)
        .set_description(message)
        .set_level(MessageLevel::Error)
        .set_buttons(MessageButtons::Ok)
        .show();
}

#[cfg(test)]
mod tests {
    use super::{
        bounded_detail, close_decision, close_notice_message, CloseChoice, EXIT_LABEL, RETURN_LABEL,
    };
    use rfd::MessageDialogResult;

    #[test]
    fn only_the_explicit_exit_label_may_end_the_session() {
        let exit = MessageDialogResult::Custom(EXIT_LABEL.to_string());
        assert_eq!(close_decision(&exit), CloseChoice::Exit);
    }

    #[test]
    fn x_esc_cancel_and_the_default_button_return_to_the_editor() {
        // X / Esc reach us as the raw Cancel result; RETURN_LABEL is the default first button.
        for result in [
            MessageDialogResult::Cancel,
            MessageDialogResult::Ok,
            MessageDialogResult::Yes,
            MessageDialogResult::No,
            MessageDialogResult::Custom(RETURN_LABEL.to_string()),
        ] {
            assert_eq!(close_decision(&result), CloseChoice::ReturnToEdit, "{result:?}");
        }
    }

    #[test]
    fn unknown_custom_labels_never_end_the_session() {
        for stray in ["强制退出", "退出", "quit", ""] {
            let result = MessageDialogResult::Custom(stray.to_string());
            assert_eq!(close_decision(&result), CloseChoice::ReturnToEdit, "{stray:?}");
        }
    }

    #[test]
    fn labels_are_distinct_so_the_decision_cannot_be_confused() {
        assert_ne!(EXIT_LABEL, RETURN_LABEL);
        assert!(!EXIT_LABEL.is_empty());
        assert!(!RETURN_LABEL.is_empty());
    }

    #[test]
    fn bounded_detail_strips_control_chars_and_truncates() {
        assert_eq!(bounded_detail("  有 1 份预览  "), "有 1 份预览");
        assert_eq!(bounded_detail("a\r\nb\tc"), "abc");
        let long = "长".repeat(500);
        assert_eq!(bounded_detail(&long).chars().count(), 240);
        assert_eq!(bounded_detail(""), "");
        assert_eq!(bounded_detail("   "), "");
    }

    #[test]
    fn close_message_is_honest_about_saved_and_unsaved_content() {
        let with_detail = close_notice_message("目标草稿尚未保存，退出后会丢失");
        assert!(with_detail.contains("目标草稿尚未保存，退出后会丢失"));
        // Saved drafts: recoverable. Unsaved input: lost. Never conflate the two.
        assert!(with_detail.contains("已保存到本机的草稿不会丢失"));
        assert!(with_detail.contains("尚未保存到本机的输入会退出后丢失"));
        assert!(with_detail.contains("结果未知"));
        // X / Esc must be documented as return-to-edit, not as an exit path.
        assert!(with_detail.contains("按 X 或 Esc 也会返回编辑，不会退出"));
        let without_detail = close_notice_message("");
        assert!(without_detail.contains("有未完成的编辑或预览"));
    }
}
