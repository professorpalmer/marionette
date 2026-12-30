//! What the user does about an input that the backend refused (`inputFailureMessage` in
//! `inputFailure.ts`): never the error body or a path of the backend.

pub use marionette_wire::input_failure as message;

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
