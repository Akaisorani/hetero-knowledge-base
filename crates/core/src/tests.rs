use std::{collections::BTreeSet, fs, path::PathBuf};

use anyhow::Result;

use super::*;

#[tokio::test]
async fn decisions_project_effective_time_and_hold_stale_updates() -> Result<()> {
    let temporary = tempfile::tempdir()?;
    let source = temporary.path().join("source");
    let data = temporary.path().join("data");
    fs::create_dir(&source)?;
    fs::write(
        source.join("first.md"),
        "Decision Atlas.Route | 2026-01-01 | confirmed | north\n",
    )?;
    fs::write(
        source.join("future.md"),
        "Decision Atlas.Route | 2026-12-01 | confirmed | west\n",
    )?;
    let latest = source.join("update.md");
    let project = |day| {
        let question = format!("As of {day} what is the confirmed Atlas.Route decision?");
        let data = data.clone();
        async move {
            let result = search(
                &data,
                &question,
                SearchOptions {
                    retrieval_mode: RetrievalMode::Prepared,
                    hops: 1,
                    ..Default::default()
                },
            )
            .await?;
            Ok::<_, anyhow::Error>(result.context.expect("prepared context").text)
        }
    };
    ingest(&data, &source, ScanOptions::default()).await?;
    assert!(project("2026-06-05").await?.contains("confirmed | north"));
    fs::write(
        &latest,
        "Decision Atlas.Route | 2026-06-01 | withdrawn | -\n",
    )?;
    ingest(&data, &source, ScanOptions::default()).await?;
    let current = project("2026-06-05").await?;
    assert!(current.contains("withdrawn | -"));
    assert!(!current.contains("confirmed | north"));
    assert!(!current.contains("confirmed | west"));
    assert!(project("2026-05-31").await?.contains("confirmed | north"));

    fs::write(
        &latest,
        "Decision Atlas.Route | 2026-06-01 | confirmed | south\n",
    )?;
    assert!(!project("2026-06-05").await?.contains("confirmed | north"));
    ingest(&data, &source, ScanOptions::default()).await?;
    let current = project("2026-06-05").await?;
    assert!(current.contains("confirmed | south"));
    assert!(!current.contains("withdrawn"));
    assert!(project("2026-12-15").await?.contains("confirmed | west"));
    Ok(())
}

#[tokio::test]
async fn prepared_reply_keeps_both_context_turns_with_exact_offsets() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let source = tmp.path().join("source");
    let data = tmp.path().join("data");
    fs::create_dir(&source)?;
    let opening = "I finished my first screenplay about an ocean crossing last Friday.";
    let question = "What's it about?";
    let answer = "It's a mix of drama and romance!";
    let messages = serde_json::json!([
        {"message_id":"a", "author_id":"Joanna", "role":"member", "created_at":"2026-12-03T01:00:00Z","content":opening},
        {"message_id":"b", "author_id":"Nate", "role":"member", "created_at":"2026-12-03T01:01:00Z","content":question},
        {"message_id":"c", "author_id":"Joanna", "role":"member", "created_at":"2026-12-03T01:02:00Z","content":answer}
    ]);
    let path = source.join("chat.json");
    fs::write(
        &path,
        serde_json::to_vec(&serde_json::json!({
            "conversations":[{"conv_id":"one","messages":messages}]
        }))?,
    )?;
    ingest(&data, &source, ScanOptions::default()).await?;
    let options = SearchOptions {
        retrieval_mode: RetrievalMode::Prepared,
        hops: 0,
        ..Default::default()
    };
    let query = "What genre is Joanna's first screenplay?";
    let found = search(&data, query, options.clone()).await?;
    let annotated = found
        .evidence
        .iter()
        .find(|hit| hit.source.message_id.as_deref() == Some("c"))
        .and_then(|hit| hit.preparation.as_ref())
        .expect("the answer carries context");
    assert_eq!(annotated.kind, "topic_reply");
    for (proof, original) in annotated
        .summary_quotes
        .iter()
        .zip([opening, question, answer])
    {
        assert_eq!(
            original.get(proof.start_byte..proof.end_byte),
            Some(proof.excerpt.as_str())
        );
    }
    fs::write(path, "changed original")?;
    assert!(search(&data, query, options).await?.evidence.is_empty());
    Ok(())
}

#[tokio::test]
async fn prepared_topic_fragment_links_adjacent_statements() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let source = dir.path().join("source");
    let data = dir.path().join("data");
    fs::create_dir(&source)?;
    let chat = serde_json::json!({"conversations":[{"conv_id":"project","messages":[
        {"message_id":"first","author_id":"a","role":"member","created_at":"2026-12-03T01:00:00Z","content":"The copper spindle installation is complete."},
        {"message_id":"second","author_id":"b","role":"member","created_at":"2026-12-03T01:01:00Z","content":"Calibration starts on Thursday."}
    ]}]});
    fs::write(source.join("discussion.json"), serde_json::to_vec(&chat)?)?;
    ingest(&data, &source, ScanOptions::default()).await?;
    let options = SearchOptions {
        retrieval_mode: RetrievalMode::Prepared,
        hops: 0,
        ..Default::default()
    };
    let result = search(&data, "copper spindle calibration", options).await?;
    let proof = result
        .evidence
        .iter()
        .filter_map(|row| row.preparation.as_ref())
        .find(|prep| prep.kind == "topic_fragment")
        .expect("adjacent statements form a topic fragment");
    assert_eq!(proof.summary_quotes.len(), 2);
    for quote in &proof.summary_quotes {
        let original =
            crate::workspace::evidence(&data, &quote.object_id, Some(quote.file_version))?
                .text
                .expect("citation text");
        assert_eq!(
            original.get(quote.start_byte..quote.end_byte),
            Some(quote.excerpt.as_str())
        );
    }
    Ok(())
}

#[tokio::test]
async fn prepared_relation_path_checks_both_original_files() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let source = tmp.path().join("source");
    let data = tmp.path().join("data");
    fs::create_dir(&source)?;
    let claims = [
        (
            "service.md",
            "Iris Gateway depends on Cobalt Queue.",
            "Iris Gateway",
            "depends_on",
            "Cobalt Queue",
        ),
        (
            "queue.md",
            "Cobalt Queue uses Quartz Storage.",
            "Cobalt Queue",
            "uses",
            "Quartz Storage",
        ),
    ];
    for (name, quote, ..) in claims {
        fs::write(source.join(name), quote)?;
    }
    ingest(&data, &source, ScanOptions::default()).await?;
    let batch = facts::prepare(&data, &source, 10)?;
    let drafts: Vec<_> = batch
        .inputs
        .iter()
        .map(|input| {
            let (_, quote, left, predicate, right) = claims
                .iter()
                .find(|(_, quote, ..)| input.text.contains(quote))
                .unwrap();
            facts::ObjectDraft {
                claims: vec![],
                object_id: input.object_id.clone(),
                entities: [left, right]
                    .into_iter()
                    .map(|name| facts::EntityDraft {
                        name: (*name).into(),
                        kind: "component".into(),
                        quote: (*quote).into(),
                        confidence: 0.95,
                    })
                    .collect(),
                relations: vec![facts::RelationDraft {
                    subject: (*left).into(),
                    predicate: (*predicate).into(),
                    object: (*right).into(),
                    quote: (*quote).into(),
                    confidence: 0.95,
                }],
            }
        })
        .collect();
    facts::publish(&data, &batch, "fixture", &drafts)?;
    let options = SearchOptions {
        retrieval_mode: RetrievalMode::Prepared,
        hops: 2,
        ..Default::default()
    };
    let query = "Iris Gateway downstream storage";
    let without_graph = search(
        &data,
        query,
        SearchOptions {
            hops: 0,
            ..options.clone()
        },
    )
    .await?;
    assert!(without_graph.evidence.iter().all(|row| {
        row.preparation
            .as_ref()
            .is_none_or(|item| item.relation_steps.is_empty())
    }));
    let found = search(&data, query, options.clone()).await?;
    let chain = found
        .evidence
        .iter()
        .filter_map(|row| row.preparation.as_ref())
        .find(|row| row.kind == "derived_relation_path")
        .expect("published relations form a path");
    assert_eq!(chain.relation_steps.len(), 2);
    assert_eq!(
        chain.relation_steps[0].object,
        chain.relation_steps[1].subject
    );
    assert_eq!(chain.relation_steps[1].object, "Quartz Storage");
    assert_ne!(
        chain.relation_steps[0].evidence.object_id,
        chain.relation_steps[1].evidence.object_id
    );
    let reverse = search(&data, "Quartz Storage upstream gateway", options.clone()).await?;
    let chain = reverse
        .evidence
        .iter()
        .filter_map(|row| row.preparation.as_ref())
        .find(|row| row.kind == "derived_relation_path")
        .expect("object endpoint reaches the source");
    assert_eq!(chain.relation_steps[0].object, "Quartz Storage");
    assert_eq!(chain.relation_steps[1].subject, "Iris Gateway");
    fs::write(
        source.join("service.md"),
        "Iris Gateway is now independent.",
    )?;
    let updated = search(&data, query, options).await?;
    assert!(updated.evidence.iter().all(|row| {
        row.preparation
            .as_ref()
            .is_none_or(|candidate| candidate.kind != "derived_relation_path")
    }));
    Ok(())
}

#[test]
fn source_preview_applies_scan_selection_without_parsing_source_text() -> Result<()> {
    let temp = tempfile::tempdir()?;
    fs::write(temp.path().join("proposal.md"), "hello")?;
    fs::write(temp.path().join("large.md"), "larger")?;
    fs::write(temp.path().join("notes.txt"), "other type")?;
    fs::write(temp.path().join("api_key.txt"), "excluded")?;
    fs::write(temp.path().join("image.bin"), [0u8; 1])?;
    let preview = ingestion::preview(
        temp.path(),
        &ScanOptions {
            extensions: Some(BTreeSet::from(["md".into()])),
            max_file_bytes: 5,
            ..Default::default()
        },
    )?;
    assert_eq!((preview.selected_files, preview.selected_bytes), (1, 5));
    assert_eq!(
        (
            preview.oversized,
            preview.filtered,
            preview.excluded,
            preview.unsupported
        ),
        (1, 1, 1, 1)
    );
    assert_eq!(preview.extensions.get("md"), Some(&1));
    Ok(())
}

#[tokio::test]
async fn automatic_scan_keeps_its_enabled_source_binding() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let data = tmp.path().join("workspace");
    let source = tmp.path().join("source");
    let outside = tmp.path().join("outside");
    fs::create_dir(&source)?;
    fs::create_dir(&outside)?;
    fs::write(source.join("doc.txt"), "first version")?;
    let published = ingest(&data, &source, ScanOptions::default()).await?;
    let automatic = ScanOptions {
        expected_source_id: Some(published.source_id.clone()),
        ..ScanOptions::default()
    };
    assert!(ingest(&data, &outside, automatic.clone()).await.is_err());
    assert_eq!(workspace::sources(&data)?.len(), 1);
    fs::write(source.join("doc.txt"), "a new version")?;
    assert_ne!(
        ingest(&data, &source, automatic.clone()).await?.generation,
        published.generation
    );
    workspace::change_source(&data, &published.source_id, Some(false)).await?;
    assert!(ingest(&data, &source, automatic).await.is_err());
    Ok(())
}

#[tokio::test]
async fn contextual_search_uses_verified_nearby_messages_without_crossing_conversations()
-> Result<()> {
    let temp = tempfile::tempdir()?;
    let data = temp.path().join("workspace");
    let source = temp.path().join("source");
    fs::create_dir(&source)?;
    let message = |id: &str, at: &str, content: &str| {
        serde_json::json!({
            "message_id": id, "author_id": "author", "role": "member",
            "created_at": at, "content": content
        })
    };
    let anchor = "plum-colored deadline zircon optics";
    let export = serde_json::json!({
        "conversations": [
            {"conv_id": "project", "messages": [
                message("a", "2026-11-30T12:00:00Z", anchor),
                message("b", "2026-11-30T12:04:00Z", "The manager confirmed Tuesday."),
                message("late", "2026-11-30T14:00:00Z", "Individual administrative note.")
            ]},
            {"conv_id": "separate", "messages": [
                message("other", "2026-11-30T12:01:00Z", "Another room's contents.")
            ]}
        ]
    });
    let path = source.join("dialog.json");
    fs::write(&path, serde_json::to_vec(&export)?)?;
    ingest(&data, &source, ScanOptions::default()).await?;
    let settings = SearchOptions {
        top_k: 1,
        limit: 2,
        hops: 0,
        retrieval_mode: RetrievalMode::Contextual,
        ..Default::default()
    };
    let flat = search(&data, anchor, settings.clone()).await?;
    assert_eq!(flat.evidence.len(), 1);
    assert_eq!(flat.evidence[0].source.message_id.as_deref(), Some("a"));
    let with_graph = SearchOptions {
        hops: 1,
        ..settings
    };
    let linked = search(&data, anchor, with_graph.clone()).await?;
    assert_eq!(linked.evidence.len(), 2);
    assert_eq!(linked.evidence[1].source.message_id.as_deref(), Some("b"));
    assert_eq!(linked.evidence[1].relation, "NEXT_MESSAGE");
    assert_eq!(
        linked.evidence[1].relation_evidence_id,
        linked.evidence[0].object_id
    );
    fs::write(&path, b"changed original")?;
    let stale = search(&data, anchor, with_graph).await?;
    assert!(stale.evidence.is_empty());
    Ok(())
}

#[tokio::test]
async fn guided_graph_follows_relevant_path_and_discards_other_direction() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let source = tmp.path().join("source");
    let data = tmp.path().join("workspace");
    fs::create_dir(&source)?;
    let messages: Vec<_> = [
        ("noise", "An unrelated lunch order arrived."),
        ("root", "The optical calibration discussion starts here."),
        ("middle", "The optical calibration jig needs alignment."),
        (
            "answer",
            "The calibration alignment tolerance is three millimeters.",
        ),
    ]
    .into_iter()
    .enumerate()
    .map(|(index, (message_id, content))| {
        serde_json::json!({
            "message_id": message_id, "created_at": format!("2026-12-03T08:0{index}:00Z"),
            "role":"member", "author_id":"fixture", "content":content
        })
    })
    .collect();
    fs::write(
        source.join("dialog.json"),
        serde_json::to_vec(&serde_json::json!({
            "conversations":[{"conv_id":"work","messages":messages}]
        }))?,
    )?;
    ingest(&data, &source, ScanOptions::default()).await?;
    let settings = SearchOptions {
        retrieval_mode: RetrievalMode::Guided,
        ..Default::default()
    };
    let ranked = search(
        &data,
        "optical calibration",
        SearchOptions {
            hops: 0,
            ..settings.clone()
        },
    )
    .await?;
    let root = ranked
        .evidence
        .iter()
        .find(|row| row.source.message_id.as_deref() == Some("root"))
        .unwrap();
    let branch = search(
        &data,
        "calibration alignment tolerance",
        SearchOptions {
            focus_object: Some(root.object_id.clone()),
            hops: 2,
            ..settings
        },
    )
    .await?;
    let answer = branch
        .evidence
        .iter()
        .find(|row| row.source.message_id.as_deref() == Some("answer"))
        .unwrap();
    assert_eq!(answer.path.len(), 2);
    assert_eq!(answer.path[0].from, root.object_id);
    assert_eq!(answer.path[0].to, answer.path[1].from);
    assert!(branch.graph_pruned > 0);
    assert!(
        branch
            .evidence
            .iter()
            .all(|row| row.source.message_id.as_deref() != Some("noise"))
    );
    Ok(())
}

#[tokio::test]
async fn a_failed_first_scan_allows_a_smaller_source_but_a_published_source_keeps_its_scope()
-> Result<()> {
    let temp = tempfile::tempdir()?;
    let data = temp.path().join("workspace");
    let parent = temp.path().join("courses");
    let child = parent.join("machine-learning");
    fs::create_dir_all(&child)?;
    fs::write(parent.join("big.txt"), "a source over the test budget")?;
    fs::write(child.join("notes.txt"), "a smaller scope")?;
    let options = ScanOptions {
        max_total_bytes: 16,
        ..Default::default()
    };
    assert!(ingestion::preview(&parent, &options)?.over_byte_budget);
    assert!(ingest(&data, &parent, options).await.is_err());
    assert_eq!(workspace::sources(&data)?[0].scan_state, "failed");
    let first = ingest(&data, &child, ScanOptions::default()).await?;
    assert_eq!(workspace::sources(&data)?.len(), 1);
    assert!(
        ingest(&data, &parent, ScanOptions::default())
            .await
            .unwrap_err()
            .to_string()
            .contains("already registered")
    );
    assert_eq!(status(&data).await?.active_generation, first.generation);
    Ok(())
}

#[tokio::test]
async fn fact_tables_plan_offline_and_join_published_candidates_to_source_objects() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let root = temp.path().join("source");
    let data = temp.path().join("workspace");
    fs::create_dir(&root)?;
    let quote = "Aurora uses Quill.";
    fs::write(root.join("design.txt"), quote)?;
    let sql = "SELECT COUNT(*) AS n FROM knowledge.relations r JOIN knowledge.entities e
               ON e.entity_id = r.subject_id WHERE r.predicate = $1";
    let params = [serde_json::json!("uses")];
    let plan = unified::inspect_agent(&data, None, sql, 10_000, &params).await?;
    assert!(plan.physical_text.matches("KnowledgeFactScanExec").count() >= 2);
    assert!(!data.exists());
    ingest(&data, &root, ScanOptions::default()).await?;
    let prepared = unified::prepare_agent(&data, None, sql, 10_000, &params).await?;
    assert_eq!(
        prepared.execute(1).await?.rows,
        serde_json::json!([{"n":0}])
    );
    let batch = facts::prepare(&data, &root, 1)?;
    let draft = serde_json::from_value(serde_json::json!({
        "object_id":batch.inputs[0].object_id,
        "entities":[
            {"name":"Aurora","kind":"system","quote":quote,"confidence":0.9},
            {"name":"Quill","kind":"system","quote":quote,"confidence":0.9}
        ],
        "relations":[{"subject":"Aurora","predicate":"uses","object":"Quill","quote":quote,"confidence":0.8}]
    }))?;
    facts::publish(&data, &batch, "fixture-model", &[draft])?;
    let sql = "SELECT r.quote, r.confidence, r.model, e.name AS target_name, o.file_version
               FROM knowledge.relations AS r JOIN knowledge.entities AS e ON e.entity_id=r.target_id
               JOIN knowledge.objects AS o ON o.object_id=r.evidence_id WHERE r.predicate=$1";
    let rows = unified::prepare_agent(&data, None, sql, 10_000, &params)
        .await?
        .execute(1)
        .await?
        .rows;
    assert_eq!(
        rows,
        serde_json::json!([{"quote":quote,"confidence":0.8,"model":"fixture-model","target_name":"Quill","file_version":1}])
    );
    Ok(())
}

/// Minimal deterministic PDF factory; no source documents are ever altered.
fn pdf_fixture(pages: &[&str]) -> Result<Vec<u8>> {
    use lopdf::{Document, Object, Stream, dictionary};
    let mut doc = Document::with_version("1.5");
    let pages_id = doc.new_object_id();
    let font = doc.add_object(
        dictionary! { "Type" => "Font", "Subtype" => "Type1", "BaseFont" => "Helvetica" },
    );
    let resources = doc.add_object(dictionary! { "Font" => dictionary! { "F1" => font } });
    let mut children = vec![];
    for text in pages {
        let content = doc.add_object(Stream::new(
            dictionary! {},
            format!("BT /F1 12 Tf 30 700 Td ({text}) Tj ET").into_bytes(),
        ));
        let page = doc.add_object(
            dictionary! { "Type" => "Page", "Parent" => pages_id, "Contents" => content },
        );
        children.push(Object::Reference(page));
    }
    doc.objects.insert(
        pages_id,
        dictionary! { "Type" => "Pages", "Kids" => children, "Count" => pages.len() as i64,
        "Resources" => resources, "MediaBox" => vec![0.into(), 0.into(), 612.into(), 792.into()] }
        .into(),
    );
    let catalog = doc.add_object(dictionary! { "Type" => "Catalog", "Pages" => pages_id });
    doc.trailer.set("Root", catalog);
    let mut bytes = vec![];
    doc.save_to(&mut bytes)?;
    Ok(bytes)
}

#[tokio::test]
async fn pdf_page_locations_empty_pages_and_corruption_are_explicit() -> Result<()> {
    let temporary = tempfile::tempdir()?;
    let root = temporary.path().join("PDF 原件");
    let data = temporary.path().join("索引");
    fs::create_dir(&root)?;
    let bytes = pdf_fixture(&[
        "Database query optimizer costs",
        "Reinforcement learning tunes configurations",
        "",
    ])?;
    // The second line is at y=700. Its position exceeds the displayed
    // height of the rotated page (612) but is inside its original media box.
    let mut doc = lopdf::Document::load_mem(&bytes)?;
    let page_id = doc.get_pages()[&2];
    doc.get_object_mut(page_id)?.as_dict_mut()?.set("Rotate", 90);
    let mut bytes = Vec::new();
    doc.save_to(&mut bytes)?;
    fs::write(root.join("paper.pdf"), &bytes)?;
    fs::write(root.join("broken.pdf"), b"%PDF-1.5\nbroken")?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(report.scan.pdf_files, 1);
    assert_eq!(report.scan.pdf_pages, 3);
    assert_eq!(report.scan.pdf_empty_pages, 1);
    assert_eq!(report.scan.pdf_failed, 1);
    let workspace = Workspace::open(&data, None, false)?;
    let snapshot = workspace.snapshot(report.generation.unwrap())?;
    let chunks = snapshot
        .objects()
        .filter(|o| o.searchable())
        .collect::<Vec<_>>();
    assert_eq!(chunks.len(), 2);
    assert_eq!(chunks[0].source.page, Some(1));
    assert_eq!(chunks[1].source.page, Some(2));
    assert!(chunks[1].text.contains("Reinforcement"));
    for object in chunks {
        assert_eq!(object.source.file_hash, hash(&bytes));
        assert_eq!(object.source.offset_basis, "pdfium-7881-page-utf8-v1");
        assert_eq!(
            object.source.end_offset - object.source.start_offset,
            object.text.len()
        );
    }
    let found = search(
        &data,
        "Reinforcement",
        SearchOptions {
            hops: 0,
            top_k: 2,
            ..Default::default()
        },
    )
    .await?;
    assert!(found.evidence.iter().all(|e| e.source.page.is_some()));
    assert_eq!(fs::read(root.join("paper.pdf"))?, bytes);
    let again = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(again.scan.unchanged, 1);
    Ok(())
}

#[tokio::test]
async fn failed_embedding_build_preserves_published_generation() -> Result<()> {
    let (_temp, root, data) = sources()?;
    let first = ingest(&data, &root, ScanOptions::default()).await?;
    let workspace = Workspace::open(&data, None, false)?;
    let mut snapshot = workspace.snapshot(first.generation.unwrap())?;
    // Simulate an interrupted/new unsupported model generation, with old data intact.
    snapshot.model = "unknown-embedding-profile".into();
    let pending = workspace.stage(&snapshot)?;
    assert!(
        build_generation(&workspace, pending, snapshot, false)
            .await
            .is_err()
    );
    assert_eq!(workspace.active()?, first.generation);
    assert_eq!(workspace.status()?.model, MODEL);
    assert!(
        !search(&data, "group_by_root", SearchOptions::default())
            .await?
            .evidence
            .is_empty()
    );
    Ok(())
}

#[tokio::test]
#[ignore = "requires the pinned model and staged ONNX Runtime; run setup-local-model.ps1 and build.ps1"]
async fn real_local_embeddings_rebuild_and_cross_language_retrieval() -> Result<()> {
    let temporary = tempfile::tempdir()?;
    let root = temporary.path().join("语料");
    let data = temporary.path().join("索引");
    fs::create_dir(&root)?;
    fs::write(
        root.join("database.txt"),
        "A database optimizer estimates query execution costs and selects efficient join orders.",
    )?;
    fs::write(
        root.join("cooking.txt"),
        "Bake chocolate cake with flour, butter, eggs and sugar.",
    )?;
    fs::write(
        root.join("astronomy.txt"),
        "A telescope observes distant galaxies, stars and planets.",
    )?;
    let first = ingest(&data, &root, ScanOptions::default()).await?;
    let model_dir =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../.local/models/multilingual-e5-small");
    let model = embedding::LocalModel::from_directory(&model_dir)?;
    let next = reembed(&data, model).await?;
    assert!(next > first.generation.unwrap());
    let bundle = search(
        &data,
        "数据库如何选择高效的连接顺序？",
        SearchOptions {
            hops: 0,
            top_k: 1,
            ..Default::default()
        },
    )
    .await?;
    assert!(!bundle.test_embedding);
    assert!(bundle.evidence[0].source.path.ends_with("database.txt"));
    assert_eq!(bundle.embedding_model, embedding::E5_ID);
    let unchanged = ingest(&data, &root, ScanOptions::default()).await?;
    assert!(unchanged.reused_generation);
    assert_eq!(unchanged.model, embedding::E5_ID);
    let workspace = Workspace::open(&data, None, false)?;
    let snapshot = workspace.snapshot(next)?;
    assert_eq!(workspace.status()?.model, embedding::E5_ID);
    assert_eq!(workspace.status()?.dimensions, 384);
    let mut provider = embedding::Provider::open(&snapshot)?;
    let long = "数据库查询执行计划优化。 ".repeat(400);
    let vector = provider.embed(&long, false)?;
    assert_eq!(vector.len(), 384);
    assert!((vector.iter().map(|v| v * v).sum::<f32>() - 1.0).abs() < 1e-4);
    Ok(())
}

fn sources() -> Result<(tempfile::TempDir, PathBuf, PathBuf)> {
    let temporary = tempfile::tempdir()?;
    let root = temporary.path().join("只读语料 files");
    let data = temporary.path().join("index");
    fs::create_dir(&root)?;
    fs::write(
        root.join("design.md"),
        "# Parameter flow\n\nUse group_by_root for parameter propagation.\n",
    )?;
    fs::write(
        root.join("second.md"),
        "# Batch semantics\n\nUse group_by_root for shared neighbours.\n",
    )?;
    fs::write(root.join("planner.rs"), "pub fn group_by_root() {}\n")?;
    Ok((temporary, root, data))
}

#[tokio::test]
async fn incremental_move_update_delete_and_source_preservation() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    fs::write(
        root.join(".env"),
        "ATLAS_HOME=SECRET_DO_NOT_INDEX\n# PRIVATE_COMMENT",
    )?;
    fs::write(root.join("id_ed25519"), "PRIVATE_FIXTURE")?;
    let before = fs::read(root.join("design.md"))?;
    let first = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(first.scan.indexed, 4);
    assert!(first.scan.excluded >= 1);
    assert_eq!(before, fs::read(root.join("design.md"))?);
    let workspace = Workspace::open(&data, None, false)?;
    let initial = workspace.snapshot(first.generation.unwrap())?;
    let serialized = serde_json::to_string(&initial)?;
    for secret in [
        "SECRET_DO_NOT_INDEX",
        "PRIVATE_COMMENT",
        "PRIVATE_FIXTURE",
        "id_ed25519",
    ] {
        assert!(!serialized.contains(secret));
    }
    let config = initial
        .files
        .iter()
        .find(|f| f.relative_path == ".env")
        .unwrap();
    assert!(
        config
            .objects
            .iter()
            .any(|o| o.searchable() && o.text.contains("ATLAS_HOME"))
    );
    let design = initial
        .files
        .iter()
        .find(|f| f.relative_path == "design.md")
        .unwrap();
    let design_id = design.id.clone();
    let object_ids = design
        .objects
        .iter()
        .map(|o| o.id.clone())
        .collect::<Vec<_>>();
    let second = ingest(&data, &root, ScanOptions::default()).await?;
    assert!(second.reused_generation);
    assert_eq!(first.generation, second.generation);
    fs::rename(root.join("design.md"), root.join("renamed.md"))?;
    let moved = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(moved.scan.moved, 1);
    let state = workspace.snapshot(moved.generation.unwrap())?;
    let file = state
        .files
        .iter()
        .find(|f| f.relative_path == "renamed.md")
        .unwrap();
    assert_eq!(file.id, design_id);
    assert_eq!(
        file.objects
            .iter()
            .map(|o| o.id.clone())
            .collect::<Vec<_>>(),
        object_ids
    );
    fs::write(root.join("renamed.md"), "Changed source group_by_root\n")?;
    let stale = search(&data, "group_by_root", SearchOptions::default()).await?;
    assert!(
        stale
            .stale_sources
            .iter()
            .any(|p| p.ends_with("renamed.md"))
    );
    assert!(
        stale
            .evidence
            .iter()
            .all(|e| !e.source.path.ends_with("renamed.md"))
    );
    let updated = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(updated.scan.updated, 1);
    let state = workspace.snapshot(updated.generation.unwrap())?;
    let file = state.files.iter().find(|f| f.id == design_id).unwrap();
    assert_eq!(file.version, 2);
    fs::remove_file(root.join("renamed.md"))?;
    let deleted = ingest(&data, &root, ScanOptions::default()).await?;
    assert_eq!(deleted.scan.deleted, 1);
    assert!(
        !workspace
            .generation_dir(updated.generation.unwrap())
            .exists()
    );
    let found = search(&data, "group_by_root", SearchOptions::default()).await?;
    assert!(found.evidence.iter().all(|e| e.source.file_id != design_id));
    Ok(())
}

#[tokio::test]
async fn shared_neighbours_duplicate_edges_missing_metadata_and_baseline() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    let workspace = Workspace::open(&data, None, false)?;
    let snapshot = workspace.snapshot(report.generation.unwrap())?;
    let seeds = snapshot
        .objects()
        .filter(|o| o.kind == "chunk" && o.source.path.ends_with(".md"))
        .map(|o| o.id.clone())
        .collect::<Vec<_>>();
    let symbol = snapshot
        .objects()
        .find(|o| o.kind == "symbol")
        .unwrap()
        .id
        .clone();
    let duplicate_graph = data.join("duplicate-edges.lbdb");
    let mut duplicated = snapshot.clone();
    duplicated.edges.extend(snapshot.edges.clone());
    engines::write_graph(&duplicate_graph, &duplicated)?;
    {
        let graph = engines::graph(&duplicate_graph, true)?;
        let conn = lbug::Connection::new(&graph)?;
        let labels = conn.query("MATCH (n:Object) WHERE n.kind = 'chunk' RETURN n.id, n.summary_title")?;
        let stored = labels.into_iter().map(|row| match &row[..] {
            [lbug::Value::String(id), lbug::Value::String(label)] => (id.clone(),label.clone()),
            _ => panic!("invalid graph node"),
        }).collect::<std::collections::BTreeMap<_,_>>();
        let expected = snapshot.objects().filter(|o| o.kind=="chunk")
            .map(|o| (o.id.clone(),o.summary_title.clone())).collect::<std::collections::BTreeMap<_,_>>();
        assert!(expected.values().any(|title| !title.is_empty()));
        assert_eq!(stored,expected);
    }
    let expansion = engines::expand(&duplicate_graph, &seeds, 1, 100, || Ok(5_000))?;
    assert_eq!(
        expansion
            .links
            .iter()
            .filter(|l| l.related == symbol)
            .count(),
        2
    );
    let keys = expansion
        .links
        .iter()
        .map(|l| (&l.root, &l.related, &l.relation))
        .collect::<BTreeSet<_>>();
    assert_eq!(keys.len(), expansion.links.len());
    let hits = seeds
        .iter()
        .map(|id| engines::Hit {
            id: id.clone(),
            score: 1.0,
        })
        .collect::<Vec<_>>();
    let mut links = expansion.links.clone();
    links.extend(expansion.links.clone());
    links.push(Link {
        root: seeds[0].clone(),
        related: "missing-object".into(),
        relation: "RELATED_TO".into(),
        evidence: seeds[0].clone(),
        method: "test".into(),
        confidence: 1.0,
        depth: 1,
    });
    let objects = snapshot.objects().cloned().collect::<Vec<_>>();
    let joined = engines::join(&hits, &links, &objects).await?;
    assert_eq!(joined.iter().filter(|row| row.1 == symbol).count(), 2);
    assert!(joined.iter().all(|row| row.1 != "missing-object"));
    workspace.catalog()?.execute(
        "DELETE FROM knowledge_objects WHERE generation=?1 AND object_id=?2",
        rusqlite::params![report.generation.unwrap(), symbol],
    )?;
    let inconsistent = search(&data, "group_by_root", SearchOptions::default()).await?;
    assert!(inconsistent.missing_objects.contains(&symbol));
    assert!(inconsistent.evidence.iter().all(|e| e.object_id != symbol));
    repair(&data).await?;
    assert!(
        search(&data, "group_by_root", SearchOptions::default())
            .await?
            .missing_objects
            .is_empty()
    );
    let baseline = search(
        &data,
        "group_by_root",
        SearchOptions {
            hops: 0,
            ..Default::default()
        },
    )
    .await?;
    assert_eq!(baseline.graph_batches, 0);
    assert!(baseline.evidence.iter().all(|e| e.relation == "MATCH"));
    assert!(baseline.test_embedding);
    Ok(())
}

#[tokio::test]
async fn interrupted_generation_is_invisible_and_repairable() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    let workspace = Workspace::open(&data, None, false)?;
    let snapshot = workspace.snapshot(report.generation.unwrap())?;
    let pending = workspace.stage(&snapshot)?;
    workspace.reset_unpublished(pending)?;
    workspace.job(pending, "lance", "running", None)?;
    engines::write_vectors(
        &workspace.generation_dir(pending).join("vectors"),
        &std::sync::Arc::new(snapshot),
        None,
    )
    .await?;
    workspace.job(pending, "lance", "succeeded", None)?;
    // Simulate exit after durable vector commit, before graph publication.
    drop(workspace);
    assert_eq!(
        search(&data, "group_by_root", SearchOptions::default())
            .await?
            .generation,
        report.generation.unwrap()
    );
    assert_eq!(repair(&data).await?, pending);
    let workspace = Workspace::open(&data, None, false)?;
    assert_eq!(workspace.active()?, Some(pending));
    assert!(workspace.pending()?.is_empty());
    assert!(
        !search(&data, "group_by_root", SearchOptions::default())
            .await?
            .evidence
            .is_empty()
    );
    Ok(())
}

#[tokio::test]
async fn failed_scan_and_unsafe_workspace_do_not_publish_or_write_sources() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    let failed = ingest(
        &data,
        &root,
        ScanOptions {
            max_files: 1,
            ..Default::default()
        },
    )
    .await;
    assert!(failed.is_err());
    assert_eq!(status(&data).await?.active_generation, report.generation);
    let nested = root.join("do-not-create");
    assert!(
        ingest(&nested, &root, ScanOptions::default())
            .await
            .is_err()
    );
    assert!(!nested.exists());
    Ok(())
}

#[tokio::test]
async fn chat_messages_are_persisted_and_empty_generation_is_queryable() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    fs::write(
        root.join("chat.json"),
        r#"{"conversations":[{"conv_id":"c","title":"test","messages":[{"message_id":"m","role":"user","content":"group_by_root discussion"}]}]}"#,
    )?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    let workspace = Workspace::open(&data, None, false)?;
    let count: i64 = workspace
        .catalog()?
        .query_row("SELECT count(*) FROM messages", [], |r| r.get(0))?;
    assert_eq!(count, 1);
    assert!(
        search(&data, "discussion", SearchOptions::default())
            .await?
            .evidence
            .iter()
            .any(|e| e.source.message_id.as_deref() == Some("m"))
    );
    for entry in fs::read_dir(&root)? {
        fs::remove_file(entry?.path())?;
    }
    let empty = ingest(&data, &root, ScanOptions::default()).await?;
    assert!(empty.generation > report.generation);
    assert!(
        search(&data, "anything", SearchOptions::default())
            .await?
            .evidence
            .is_empty()
    );
    Ok(())
}

#[test]
fn utf8_boundaries_and_legacy_encoding() -> Result<()> {
    let temporary = tempfile::tempdir()?;
    let root = canonical(temporary.path())?;
    let (encoded, _, _) = encoding_rs::GB18030.encode("数据库索引\n");
    fs::write(root.join("legacy.txt"), &encoded)?;
    let long = "数据库".repeat(2_500);
    fs::write(root.join("long.md"), &long)?;
    let (files, _) = ingestion::scan(&root, "source-test", &[], &ScanOptions::default())?;
    assert_eq!(files[0].encoding, "gb18030");
    assert!(files[0].objects.iter().any(|o| o.text.contains("数据库")));
    let file = files.iter().find(|f| f.relative_path == "long.md").unwrap();
    let chunks = file
        .objects
        .iter()
        .filter(|o| o.searchable())
        .collect::<Vec<_>>();
    assert!(chunks.len() > 10);
    for chunk in chunks {
        assert!(chunk.text.len() <= 2_000);
        assert_eq!(
            &long[chunk.source.start_offset..chunk.source.end_offset],
            chunk.text
        );
        assert_eq!((chunk.source.start_line, chunk.source.end_line), (1, 1));
    }
    Ok(())
}

#[tokio::test]
async fn binary_disguised_as_markdown_and_explicit_type_selection() -> Result<()> {
    let (_temporary, root, data) = sources()?;
    fs::write(root.join("office.md"), b"PK\x03\x04\0\0binary")?;
    fs::write(root.join("bad.txt"), b"binary\0content")?;
    let options = ScanOptions {
        extensions: Some(["md".to_owned(), "txt".to_owned()].into_iter().collect()),
        ..Default::default()
    };
    let report = ingest(&data, &root, options).await?;
    assert_eq!(report.scan.indexed, 2);
    assert_eq!(report.scan.filtered, 1);
    assert_eq!(report.scan.invalid_text, 1);
    assert!(!report.scan.warnings.is_empty());
    assert!(report.scan.unsupported >= 1);
    assert!(
        search(&data, "group_by_root", SearchOptions::default())
            .await?
            .evidence
            .iter()
            .all(|e| !e.source.path.ends_with(".rs"))
    );
    Ok(())
}

#[test]
#[ignore = "requires pinned local E5 and a staged ONNX runtime"]
fn e5_batch_preserves_order_mask_and_overlapping_windows() -> Result<()> {
    let dir =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../.local/models/multilingual-e5-small");
    let model = embedding::LocalModel::from_directory(&dir)?;
    let snapshot = Snapshot {
        model: model.id.clone(),
        local_model: Some(model),
        ..Snapshot::empty()
    };
    let mut provider = embedding::Provider::open(&snapshot)?;
    let long = "检索模型测试 and long windows. ".repeat(177);
    let short = [
        "",
        "中英混合",
        "hello world",
        "A much longer message with a different mask",
        "hello world",
        &long,
    ];
    let singles = short
        .iter()
        .map(|s| provider.embed(s, false))
        .collect::<Result<Vec<_>>>()?;
    let inputs = (0..140)
        .map(|n| short[n % 5])
        .chain([long.as_str()])
        .collect::<Vec<_>>();
    provider.take_stats();
    let output = provider.passages(&inputs)?;
    assert_eq!(output.len(), inputs.len());
    let stats = provider.take_stats();
    assert!(stats.calls < stats.windows && stats.max_rows > 1 && stats.max_rows <= 64);
    assert!(stats.windows > inputs.len());
    assert!(stats.padded > 0);
    for (i, v) in output.iter().enumerate() {
        let expected = &singles[if i == 140 { 5 } else { i % 5 }];
        let cosine: f32 = v.iter().zip(expected).map(|(a, b)| a * b).sum();
        assert!(cosine > 0.9999, "row {i}, cosine {cosine}");
    }
    println!("{} {stats:?}", provider.backend());
    Ok(())
}

#[test]
fn legacy_vector_build_stats_remain_readable() -> Result<()> {
    let report: engines::VectorBuild =
        serde_json::from_str(r#"{"encoded":2,"reused":5,"previous_index_unavailable":false}"#)?;
    assert_eq!((report.encoded, report.reused, report.calls), (2, 5, 0));
    Ok(())
}

#[tokio::test]
async fn lance_delta_updates_duplicate_deletes_and_compacts() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let root = tmp.path().join("source");
    let data = tmp.path().join("workspace");
    fs::create_dir(&root)?;
    for i in 0..64 {
        fs::write(root.join(format!("{i}.md")), format!("unique-sample-{i}"))?;
    }
    ingest(&data, &root, ScanOptions::default()).await?;
    let workspace = Workspace::open(&data, None, false)?;
    let metrics = || -> Result<engines::VectorBuild> {
        Ok(serde_json::from_slice(&fs::read(
            workspace
                .generation_dir(workspace.active()?.unwrap())
                .join("vector-build.json"),
        )?)?)
    };
    assert!(!metrics()?.incremental);
    fs::write(root.join("3.md"), "delta-nebula")?;
    ingest(&data, &root, ScanOptions::default()).await?;
    let m = metrics()?;
    assert!(
        m.incremental && m.linked_bytes > 0,
        "{}",
        serde_json::to_string(&m)?
    );
    assert_eq!((m.encoded, m.cached_vectors, m.rows_written), (1, 0, 1));
    fs::write(root.join("copy.md"), "delta-nebula")?;
    ingest(&data, &root, ScanOptions::default()).await?;
    let m = metrics()?;
    assert_eq!((m.encoded, m.cached_vectors, m.rows_written), (0, 1, 1));
    fs::remove_file(root.join("3.md"))?;
    ingest(&data, &root, ScanOptions::default()).await?;
    let m = metrics()?;
    assert!(m.incremental);
    assert_eq!((m.encoded, m.cached_vectors, m.rows_written), (0, 0, 0));
    let hits = search(&data, "delta-nebula", SearchOptions::default()).await?;
    assert!(
        hits.evidence
            .iter()
            .any(|e| e.source.path.ends_with("copy.md"))
    );
    assert!(hits.missing_objects.is_empty());
    for i in 10..40 {
        fs::remove_file(root.join(format!("{i}.md")))?;
    }
    ingest(&data, &root, ScanOptions::default()).await?;
    assert!(!metrics()?.incremental);
    Ok(())
}

#[tokio::test]
async fn unpublished_delta_preserves_active_rows_and_scope_changes_rebuild() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let data = tmp.path().join("data");
    let first = tmp.path().join("first");
    let second = tmp.path().join("second");
    fs::create_dir(&first)?;
    fs::create_dir(&second)?;
    for i in 0..48 {
        fs::write(first.join(format!("{i}.md")), format!("fixture-topic-{i}"))?;
    }
    fs::write(second.join("special.md"), "isolation witness")?;
    ingest(&data, &first, ScanOptions::default()).await?;
    let report = ingest(&data, &second, ScanOptions::default()).await?;
    let ws = Workspace::open(&data, None, false)?;
    let active = report.generation.unwrap();
    let old = ws.generation_dir(active).join("vectors");
    let original = ws.snapshot(active)?;
    let before = engines::archive_sample(&old, &original.model, original.dimensions()).await?;
    let mut modified = original.clone();
    modified.files.retain(|f| f.relative_path != "4.md");
    let staging = tmp.path().join("stage");
    fs::create_dir(&staging)?;
    let fresh = staging.join("vectors");
    let build = engines::write_vectors_using(
        &fresh,
        &std::sync::Arc::new(modified),
        Some(&old),
        None,
        None,
    )
    .await?;
    assert!(build.incremental);
    let changed = engines::archive_sample(&fresh, &original.model, original.dimensions()).await?;
    assert_eq!(before.len(), changed.len() + 1);
    assert_eq!(ws.active()?, Some(active));
    assert_eq!(
        engines::archive_sample(&old, &original.model, original.dimensions()).await?,
        before
    );
    // Simulate discarding an unpublished branch after a graph job fails.
    fs::remove_dir_all(staging)?;
    assert_eq!(
        engines::archive_sample(&old, &original.model, original.dimensions()).await?,
        before
    );
    let next = workspace::change_source(&data, &report.source_id, Some(false)).await?;
    let stats: engines::VectorBuild = serde_json::from_slice(&fs::read(
        ws.generation_dir(next).join("vector-build.json"),
    )?)?;
    assert!(!stats.incremental);
    let hits = search(&data, "isolation witness", SearchOptions::default()).await?;
    assert!(
        hits.evidence
            .iter()
            .all(|h| h.source.source_id != report.source_id)
    );
    Ok(())
}

#[tokio::test]
async fn symbol_links_prefer_unique_local_definitions_and_skip_ambiguous_names() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let data = tmp.path().join("data");
    let root = tmp.path().join("root");
    fs::create_dir(&root)?;
    for name in ["a", "b"] {
        fs::write(
            root.join(format!("{name}.rs")),
            "fn shared() {}\nfn local() { shared(); }",
        )?;
    }
    fs::write(root.join("ambiguous.md"), "shared local")?;
    let report = ingest(&data, &root, ScanOptions::default()).await?;
    let snapshot = Workspace::open(&data, None, false)?.snapshot(report.generation.unwrap())?;
    let mut linked = BTreeSet::new();
    for edge in snapshot.edges.iter().filter(|e| e.relation == "MENTIONS") {
        let from = snapshot.objects().find(|o| o.id == edge.from).unwrap();
        let to = snapshot.objects().find(|o| o.id == edge.to).unwrap();
        assert_eq!(from.source.file_id, to.source.file_id);
        linked.insert(from.source.file_id.clone());
    }
    assert_eq!(linked.len(), 2);
    Ok(())
}
