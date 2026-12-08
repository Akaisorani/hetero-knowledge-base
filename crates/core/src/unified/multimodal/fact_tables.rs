use super::*;
use crate::facts::{FactEvidence, PublishedFacts};
use datafusion::common::TableReference;

#[derive(Debug, Clone, Copy)]
enum FactTable {
    Entities,
    Relations,
}

impl FactTable {
    fn name(self) -> &'static str {
        match self {
            Self::Entities => "entities",
            Self::Relations => "relations",
        }
    }

    fn schema(self) -> SchemaRef {
        use DataType::{Float64, Int64, Utf8};
        let identifiers = match self {
            Self::Entities => ["entity_id", "name", "kind"],
            Self::Relations => ["subject_id", "predicate", "target_id"],
        };
        let mut fields = identifiers
            .map(|name| Field::new(name, Utf8, false))
            .to_vec();
        fields.extend([
            Field::new("evidence_id", Utf8, false),
            Field::new("quote", Utf8, false),
            Field::new("confidence", Float64, false),
            Field::new("model", Utf8, false),
            Field::new("path", Utf8, false),
            Field::new("page", Int64, true),
            Field::new("start_line", Int64, false),
            Field::new("end_line", Int64, false),
            Field::new("file_version", Int64, false),
            Field::new("quote_start", Int64, false),
            Field::new("quote_end", Int64, false),
            Field::new("generation", Int64, false),
            Field::new("source_id", Utf8, false),
        ]);
        Arc::new(Schema::new(fields))
    }

    fn rows(self, facts: &PublishedFacts, offset: usize) -> Rows {
        let row = |values: [&str; 3], proof: &FactEvidence| {
            let mut row = values.map(ScalarValue::from).to_vec();
            row.extend([
                ScalarValue::from(proof.evidence_id.as_str()),
                ScalarValue::from(proof.quote.as_str()),
                ScalarValue::from(proof.confidence),
                ScalarValue::from(proof.model.as_str()),
                ScalarValue::from(proof.source.path.as_str()),
                ScalarValue::Int64(proof.source.page.map(|page| page as i64)),
                ScalarValue::from(proof.source.start_line as i64),
                ScalarValue::from(proof.source.end_line as i64),
                ScalarValue::from(proof.source.version),
                ScalarValue::from(proof.quote_start as i64),
                ScalarValue::from(proof.quote_end as i64),
                ScalarValue::from(facts.generation),
                ScalarValue::from(proof.source.source_id.as_str()),
            ]);
            row
        };
        match self {
            Self::Entities => facts
                .entities
                .iter()
                .skip(offset)
                .take(256)
                .map(|e| row([&e.entity_id, &e.name, &e.kind], &e.evidence))
                .collect(),
            Self::Relations => facts
                .relations
                .iter()
                .skip(offset)
                .take(256)
                .map(|r| row([&r.subject_id, &r.predicate, &r.object_id], &r.evidence))
                .collect(),
        }
    }

    fn stage(self, resources: Arc<Resources>) -> Arc<Stage> {
        let schema = self.schema();
        Stage::new(
            "KnowledgeFactScanExec",
            format!("knowledge.{}, published evidence", self.name()),
            schema.clone(),
            None,
            move |_| {
                let resources = resources.clone();
                let batch_schema = schema.clone();
                let output = stream::try_unfold(0usize, move |offset| {
                    let resources = resources.clone();
                    let schema = batch_schema.clone();
                    async move {
                        resources.control.remaining_ms().map_err(external)?;
                        let facts = resources
                            .facts
                            .get_or_try_init(|| async {
                                let view = resources.view().await?;
                                tokio::task::spawn_blocking(move || {
                                    crate::facts::read_generation(&view.workspace, view.generation)
                                        .map(Arc::new)
                                })
                                .await?
                            })
                            .await
                            .map_err(external)?;
                        let rows = self.rows(facts, offset);
                        if rows.is_empty() {
                            return Ok(None);
                        }
                        let batch = adapters::row_batch(&schema, &rows).map_err(external)?;
                        Ok(Some((batch, offset + rows.len())))
                    }
                });
                Box::pin(RecordBatchStreamAdapter::new(schema.clone(), output))
            },
        )
    }
}

struct FactProvider(FactTable, Arc<Resources>);
impl std::fmt::Debug for FactProvider {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_tuple("FactProvider").field(&self.0).finish()
    }
}

fn source_value(expr: &Expr) -> Option<&str> {
    let Expr::BinaryExpr(binary) = expr else {
        return None;
    };
    if binary.op != datafusion::logical_expr::Operator::Eq {
        return None;
    }
    let (col, value) = match (&*binary.left, &*binary.right) {
        (Expr::Column(c), Expr::Literal(v, _)) | (Expr::Literal(v, _), Expr::Column(c)) => (c, v),
        _ => return None,
    };
    if col.name != "source_id" {
        return None;
    }
    match value {
        ScalarValue::Utf8(Some(s))
        | ScalarValue::LargeUtf8(Some(s))
        | ScalarValue::Utf8View(Some(s)) => Some(s),
        _ => None,
    }
}

#[async_trait::async_trait]
impl TableProvider for FactProvider {
    fn schema(&self) -> SchemaRef {
        self.0.schema()
    }
    fn table_type(&self) -> TableType {
        TableType::Base
    }
    fn supports_filters_pushdown(
        &self,
        filters: &[&Expr],
    ) -> DfResult<Vec<datafusion::logical_expr::TableProviderFilterPushDown>> {
        use datafusion::logical_expr::TableProviderFilterPushDown::{Exact, Unsupported};
        Ok(filters
            .iter()
            .map(|f| {
                if source_value(f).is_some() {
                    Exact
                } else {
                    Unsupported
                }
            })
            .collect())
    }
    async fn scan(
        &self,
        session: &dyn Session,
        projection: Option<&Vec<usize>>,
        filters: &[Expr],
        limit: Option<usize>,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        let table = self.0;
        let resources = self.1.clone();
        let sources = filters
            .iter()
            .filter_map(source_value)
            .collect::<std::collections::BTreeSet<_>>();
        let empty = sources.len() > 1;
        let source = sources.first().map(|s| s.to_string());
        let count_only = projection.is_some_and(Vec::is_empty);
        let schema = if count_only {
            Arc::new(Schema::empty())
        } else {
            self.schema()
        };
        let output = schema.clone();
        let stage = Stage::new(
            "KnowledgeFactScanExec",
            format!(
                "knowledge.{}, SQLite {}, source={}, verify originals",
                table.name(),
                if count_only {
                    "per-file row counts"
                } else {
                    "selected fact array"
                },
                source.as_deref().unwrap_or("all")
            ),
            schema,
            None,
            move |_| {
                let resources = resources.clone();
                let source = source.clone();
                let schema = output.clone();
                let stream_schema = schema.clone();
                let stream = stream::once(async move {
                    let mut batches = Vec::new();
                    if !empty {
                        let view = resources.view().await.map_err(external)?;
                        let kind = match table {
                            FactTable::Entities => crate::facts::FactKind::Entities,
                            FactTable::Relations => crate::facts::FactKind::Relations,
                        };
                        let remote = resources.remote;
                        let (facts, count) = tokio::task::spawn_blocking(move || {
                            let (mut facts, count) = crate::facts::scan_facts(
                                &view.workspace,
                                view.generation,
                                kind,
                                source.as_deref(),
                                count_only,
                            )?;
                            if remote && !count_only {
                                let roots = view.workspace.roots()?;
                                for proof in facts
                                    .entities
                                    .iter_mut()
                                    .map(|e| &mut e.evidence)
                                    .chain(facts.relations.iter_mut().map(|r| &mut r.evidence))
                                {
                                    let root = roots
                                        .get(&proof.source.source_id)
                                        .context("source unavailable")?;
                                    proof.source.path =
                                        crate::workspace::logical_path(&proof.source, root)?;
                                }
                            }
                            Ok::<_, anyhow::Error>((facts, count))
                        })
                        .await
                        .map_err(external)?
                        .map_err(external)?;
                        resources.control.remaining_ms().map_err(external)?;
                        if count_only {
                            let options =
                                arrow_array::RecordBatchOptions::new().with_row_count(Some(count));
                            batches.push(RecordBatch::try_new_with_options(
                                schema,
                                vec![],
                                &options,
                            )?);
                        } else {
                            for offset in
                                (0..facts.entities.len().max(facts.relations.len())).step_by(256)
                            {
                                batches.push(
                                    adapters::row_batch(&schema, &table.rows(&facts, offset))
                                        .map_err(external)?,
                                );
                            }
                        }
                    }
                    Ok::<_, DataFusionError>(stream::iter(batches.into_iter().map(Ok)))
                })
                .try_flatten();
                Box::pin(RecordBatchStreamAdapter::new(stream_schema, stream))
            },
        );
        if count_only {
            Ok(stage)
        } else {
            Provider(stage).scan(session, projection, &[], limit).await
        }
    }
}

pub(super) fn register(ctx: &SessionContext, resources: Arc<Resources>) -> Result<()> {
    for table in [FactTable::Entities, FactTable::Relations] {
        ctx.register_table(
            TableReference::partial("knowledge", table.name()),
            if resources.pushdown || resources.remote {
                Arc::new(FactProvider(table, resources.clone()))
            } else {
                Arc::new(Provider(table.stage(resources.clone())))
            },
        )?;
    }
    Ok(())
}

pub(super) fn catalog() -> Vec<Value> {
    [FactTable::Entities, FactTable::Relations].into_iter().map(|table| {
        let schema = table.schema();
        let columns = schema.fields().iter().map(|field| json!({
            "name": field.name(), "type": field.data_type().to_string(), "nullable": field.is_nullable()
        })).collect::<Vec<_>>();
        json!({"name":format!("knowledge.{}", table.name()), "columns":columns, "engine":"SQLite",
            "join":"evidence_id = knowledge.objects.object_id", "grain":"one extracted candidate per supporting evidence"})
    }).collect()
}
