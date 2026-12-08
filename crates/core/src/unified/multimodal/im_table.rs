//! Fields of the verified message relation, shared by scans and key lookups.
use super::*;
use crate::model::Object;

pub(super) fn fields() -> Vec<Field> {
    use DataType::{Int64, Utf8};
    let mut cols = [
        "object_id",
        "source_id",
        "file_id",
        "path",
        "conversation_id",
        "conversation_title",
        "message_id",
        "role",
        "content",
    ]
    .map(|s| Field::new(s, Utf8, false))
    .to_vec();
    cols.extend(
        [
            "raw_conversation_id",
            "logical_conversation_id",
            "logical_message_id",
            "provider",
            "tenant_id",
            "account_id",
            "conversation_kind",
            "author_id",
            "display_name",
            "created_at",
            "created_at_utc",
            "edited_at_utc",
            "thread_root_id",
            "reply_to_id",
        ]
        .map(|s| Field::new(s, Utf8, true)),
    );
    cols.extend([
        Field::new("revision", Int64, true),
        Field::new("file_version", Int64, false),
        Field::new("attachments_json", Utf8, false),
    ]);
    cols
}

pub(super) fn row(object: Object) -> Vec<ScalarValue> {
    let m = object
        .message
        .expect("message table requires message objects");
    let d = m.details;
    let s = object.source;
    let mut values = [
        object.id,
        s.source_id,
        s.file_id,
        s.path,
        m.conversation_id,
        m.conversation_title,
        s.message_id.expect("message has source key"),
        m.role,
        object.text,
    ]
    .map(ScalarValue::from)
    .to_vec();
    values.extend(
        [
            d.raw_conversation_id,
            d.logical_conversation_id,
            d.logical_message_id,
            d.provider,
            d.tenant_id,
            d.account_id,
            d.conversation_kind,
            d.author_id,
            d.display_name,
            m.created_at,
            d.created_at_utc,
            d.edited_at_utc,
            d.thread_root_id,
            d.reply_to_id,
        ]
        .map(ScalarValue::Utf8),
    );
    values.extend([
        ScalarValue::Int64(d.revision),
        ScalarValue::from(s.version),
        ScalarValue::from(
            serde_json::to_string(&d.attachments).expect("attachment fields are JSON strings"),
        ),
    ]);
    values
}
