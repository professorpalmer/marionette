//! What the user does about an input that the backend refused (`inputFailureMessage` in
//! `inputFailure.ts`): never the error body or a path of the backend.

/// The text for the `code` of a refusal, or none when the code says nothing about the input.
pub fn message(code: &str) -> Option<&'static str> {
    Some(match code {
        "input_stopped" => "Stop cancelled this input. Review your draft before sending again.",
        "input_session_changed" => "The active session changed. Return to the intended session and review your draft before sending.",
        "input_stash_expired" => "Input staging expired. Review your draft and send it again.",
        "input_attachment_limit" => "Attachment limits exceeded. Reduce the attachments in your draft before sending.",
        "input_invalid" | "input_attachment_invalid" => "The input could not be accepted. Check your draft and attachments before sending.",
        "input_attachment_corrupt" => "An attachment no longer matches its saved original. Remove or re-attach the file, then review your draft before sending.",
        "input_attachment_unavailable" | "input_attachment_unknown" => "An attachment is missing or unavailable. Re-attach the file and review your draft before sending.",
        "input_commit_uncertain" | "input_delivery_uncertain" | "input_stop_uncertain" | "input_publication_conflict" => "Input delivery could not be confirmed. Review your draft before sending again.",
        "input_held" | "input_already_attempted" | "input_handoff_conflict" | "input_terminal" => "This input is held or has already been attempted. Review your draft before sending again.",
        "input_retry_conflict" | "input_id_conflict" => "This input identity belongs to a different submission. Review your draft before sending again.",
        "input_document_missing" => "Saved input originals are missing and could not be restored. Review your draft, then send again from an open project session.",
        "input_lock_failed" | "input_storage_unavailable" => "Input storage is temporarily unavailable. Keep your draft and try again in a moment.",
        "input_owner_required" | "input_owner_invalid" | "queue_session_unbound" => "Open a workspace or pick a project session before sending. Your draft is retained.",
        "pilot_not_ready" => "No project session is ready yet. Open a workspace or pick a project session, then review your draft before sending.",
        "input_corrupt" | "input_read_failed" => "Input originals could not be verified. Evidence was left unchanged \u{2014} review your draft before sending again.",
        "input_archive_unavailable" | "input_archive_stale" => "Archived input originals could not be restored. Keep your draft and send again from the intended session.",
        "input_evidence_missing" | "input_evidence_unreadable" | "input_transcript_unreadable" => "Input evidence could not be read. Keep your draft and review it before sending again.",
        "input_restore_conflict" | "input_restore_required" => "Input restore could not complete safely. Keep your draft and review it before sending again.",
        "input_transition_invalid" | "input_unknown" => "This turn's input delivery was interrupted. Continue or Retry to send a fresh attempt.",
        c if c.starts_with("input_") => "The input needs review. Review your draft before sending again.",
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::message;

    #[test]
    fn a_refusal_of_the_input_has_a_text_and_another_failure_has_none() {
        assert!(message("input_attachment_unknown").is_some_and(|m| m.starts_with("An attachment is missing")));
        assert!(message("input_new_code").is_some_and(|m| m.starts_with("The input needs review")));
        assert_eq!(message("lease_exhausted"), None);
        assert_eq!(message(""), None);
    }
}
