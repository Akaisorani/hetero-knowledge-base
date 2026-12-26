use std::path::PathBuf;

use arrow_array::{Float32Array, Float64Array, Int64Array, StringArray};
use arrow_schema::{DataType, Field, Schema};
use futures::{TryStreamExt, stream};
use tokio::sync::OnceCell;

use crate::{SearchOptions, SearchView, complete_search, engines::Hit};

use super::*;

pub(super) fn register(ctx: &SessionContext, data: &Path, control: Control) {
    let source = Arc::new(Source {
        data: data.to_path_buf(),
        view: OnceCell::new(),
        control,
    });
    let vector = source.clone();
    table_function(ctx, "vector_search", move |args| {
        let [question, top_k] = args else {
            return Err(plan_error("usage: vector_search('query', top_k)"));
        };
        Ok(vector_plan(
            vector.clone(),
            text(question)?,
            integer(top_k, 1, 100, "top_k")? as usize,
        ))
    });
    table_function(ctx, "knowledge_evidence", move |args| {
        let [question, top_k, hops, limit] = args else {
            return Err(plan_error(
                "usage: knowledge_evidence('query', top_k, hops, limit)",
            ));
        };
        let options = SearchOptions {
            top_k: integer(top_k, 1, 100, "top_k")? as usize,
            hops: integer(hops, 0, 3, "hops")? as usize,
            limit: integer(limit, 1, 1_000, "limit")? as usize,
            ..Default::default()
        };
        Ok(evidence_plan(source.clone(), text(question)?, options))
    });
}

struct Source {
    data: PathBuf,
    view: OnceCell<SearchView>,
    control: Control,
}
impl Source {
    async fn view(&self) -> Result<&SearchView> {
        self.control.remaining_ms()?;
        self.view
            .get_or_try_init(|| SearchView::open(&self.data))
            .await
    }
}

fn text(arg: &Expr) -> DfResult<String> {
    if let Expr::Literal(ScalarValue::Utf8(Some(s)) | ScalarValue::Utf8View(Some(s)), _) = arg
        && !s.trim().is_empty()
        && s.len() <= 4096
    {
        return Ok(s.clone());
    }
    Err(plan_error(
        "query must be a nonempty string literal of at most 4096 bytes",
    ))
}

fn vector_plan(source: Arc<Source>, question: String, k: usize) -> Arc<Stage> {
    let schema = Arc::new(Schema::new(vec![
        Field::new("object_id", DataType::Utf8, false),
        Field::new("score", DataType::Float32, false),
    ]));
    Stage::new(
        "VectorSearchExec",
        format!("LanceDB, native top_k={k}"),
        schema.clone(),
        None,
        move |_| {
            let (source, question, output) = (source.clone(), question.clone(), schema.clone());
            Box::pin(RecordBatchStreamAdapter::new(
                schema.clone(),
                stream::once(async move {
                    let hits = source
                        .view()
                        .await
                        .map_err(external)?
                        .hits(&question, k)
                        .await
                        .map_err(external)?;
                    Ok(RecordBatch::try_new(
                        output,
                        vec![
                            Arc::new(StringArray::from_iter_values(hits.iter().map(|h| &h.id))),
                            Arc::new(Float32Array::from_iter_values(hits.iter().map(|h| h.score))),
                        ],
                    )?)
                }),
            ))
        },
    )
}

fn evidence_plan(source: Arc<Source>, question: String, options: SearchOptions) -> Arc<Stage> {
    let vector = vector_plan(source.clone(), question, options.top_k);
    let schema = Arc::new(Schema::new(vec![
        Field::new("root_id", DataType::Utf8, false),
        Field::new("object_id", DataType::Utf8, false),
        Field::new("kind", DataType::Utf8, false),
        Field::new("score", DataType::Float32, false),
        Field::new("relation", DataType::Utf8, false),
        Field::new("relation_evidence_id", DataType::Utf8, false),
        Field::new("method", DataType::Utf8, false),
        Field::new("confidence", DataType::Float64, false),
        Field::new("depth", DataType::Int64, false),
        Field::new("path", DataType::Utf8, false),
        Field::new("page", DataType::Int64, true),
        Field::new("file_version", DataType::Int64, false),
        Field::new("source_json", DataType::Utf8, false),
        Field::new("excerpt", DataType::Utf8, false),
        Field::new("generation", DataType::Int64, false),
    ]));
    Stage::new(
        "KnowledgeEvidenceExec",
        format!(
            "LadybugDB graph hops={}, SQLite key lookup and source verification, DataFusion evidence join, limit={}",
            options.hops, options.limit
        ),
        schema.clone(),
        Some(vector),
        move |input| {
            let (source, options, output) = (source.clone(), options.clone(), schema.clone());
            let mut input = input.expect("knowledge evidence requires vector input");
            Box::pin(RecordBatchStreamAdapter::new(
                schema.clone(),
                stream::once(async move {
                    let mut hits = vec![];
                    while let Some(batch) = input.try_next().await? {
                        let ids =
                            crate::engines::text_column(&batch, "object_id").map_err(external)?;
                        let scores = batch
                            .column(1)
                            .as_any()
                            .downcast_ref::<Float32Array>()
                            .ok_or_else(|| external("expected Float32 scores"))?;
                        hits.extend(
                            ids.into_iter()
                                .zip(scores.values().iter())
                                .map(|(id, score)| Hit { id, score: *score }),
                        );
                    }
                    let view = source.view().await.map_err(external)?;
                    let result = complete_search(view, hits, options, Some(&source.control), None)
                        .await
                        .map_err(external)?;
                    let rows = result.evidence;
                    let locations = rows
                        .iter()
                        .map(|e| serde_json::to_string(&e.source))
                        .collect::<Result<Vec<_>, _>>()
                        .map_err(external)?;
                    Ok(RecordBatch::try_new(
                        output,
                        vec![
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.root_id),
                            )),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.object_id),
                            )),
                            Arc::new(StringArray::from_iter_values(rows.iter().map(|e| &e.kind))),
                            Arc::new(Float32Array::from_iter_values(rows.iter().map(|e| e.score))),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.relation),
                            )),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.relation_evidence_id),
                            )),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.method),
                            )),
                            Arc::new(Float64Array::from_iter_values(
                                rows.iter().map(|e| e.confidence),
                            )),
                            Arc::new(Int64Array::from_iter_values(
                                rows.iter().map(|e| e.depth as i64),
                            )),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.source.path),
                            )),
                            Arc::new(Int64Array::from_iter(
                                rows.iter().map(|e| e.source.page.map(|p| p as i64)),
                            )),
                            Arc::new(Int64Array::from_iter_values(
                                rows.iter().map(|e| e.source.version),
                            )),
                            Arc::new(StringArray::from(locations)),
                            Arc::new(StringArray::from_iter_values(
                                rows.iter().map(|e| &e.excerpt),
                            )),
                            Arc::new(Int64Array::from(vec![result.generation; rows.len()])),
                        ],
                    )?)
                }),
            ))
        },
    )
}
