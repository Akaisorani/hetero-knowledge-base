//! Shared evidence vocabulary for explicitly reported personal activities.
use crate::{Object, lexical::tokenize};

pub(crate) struct Topic {
    pub name: &'static str,
    pub cues: &'static [&'static str],
    pub actions: &'static [&'static str],
}

pub(crate) const ACTIVITIES: &[Topic] = &[
    Topic {
        name: "baking",
        cues: &[
            "bake", "baking", "bread", "baguette", "cookies", "cake", "烘焙", "面包", "法棍",
            "曲奇", "蛋糕", "烤",
        ],
        actions: &[
            "baked",
            "to bake",
            "made a",
            "tried out",
            "recipe i tried",
            "烤了",
            "做了",
        ],
    },
    Topic {
        name: "event_attendance",
        cues: &[
            "festival",
            "fest",
            "conference",
            "concert",
            "workshop",
            "meetup",
            "电影节",
            "音乐节",
            "音乐会",
            "会议",
            "活动",
        ],
        actions: &[
            "attended",
            "took part",
            "participated",
            "volunteered",
            "went to",
            "got back from",
            "got to discuss",
            "was at",
            "joined",
            "参加了",
            "出席了",
            "看了",
            "去了",
        ],
    },
    Topic {
        name: "travel",
        cues: &[
            "trip", "travel", "visited", "vacation", "flight", "旅行", "旅游", "出差", "航班",
        ],
        actions: &[
            "traveled",
            "travelled",
            "visited",
            "took a trip",
            "flew",
            "went to",
            "returned from",
            "去了",
            "到过",
            "旅行过",
            "出差了",
        ],
    },
    Topic {
        name: "exercise",
        cues: &[
            "exercise", "workout", "running", "ran", "yoga", "hiking", "hiked", "cycled", "运动",
            "跑步", "徒步", "瑜伽", "骑行",
        ],
        actions: &[
            "ran",
            "worked out",
            "completed",
            "hiked",
            "cycled",
            "went running",
            "did yoga",
            "跑了",
            "练了",
            "徒步了",
            "骑了",
        ],
    },
    Topic {
        name: "purchase",
        cues: &[
            "purchase",
            "bought",
            "buy",
            "shopping",
            "purchased",
            "购买",
            "买了",
            "下单",
        ],
        actions: &["bought", "ordered", "purchased", "买了", "下单了", "购买了"],
    },
    Topic {
        name: "dining",
        cues: &[
            "restaurant",
            "dined",
            "dining",
            "ate out",
            "cafe",
            "餐厅",
            "饭店",
            "咖啡馆",
            "外食",
        ],
        actions: &[
            "ate at", "dined", "went to", "tried", "ordered", "吃了", "去吃", "喝了",
        ],
    },
    Topic {
        name: "media_consumption",
        cues: &[
            "book", "film", "movie", "watched", "reading", "播客", "电影", "阅读", "书",
        ],
        actions: &[
            "read",
            "finished reading",
            "watched",
            "listened to",
            "看完了",
            "读完了",
            "听了",
        ],
    },
];

pub(crate) const PREFERENCES: &[(&str, &[&str])] = &[
    (
        "commute_audio",
        &["commute", "通勤", "podcast", "播客", "audiobook"],
    ),
    (
        "food",
        &[
            "food",
            "dishes",
            "cuisine",
            "restaurant",
            "eat",
            "drink",
            "早餐",
            "美食",
            "食物",
            "餐厅",
            "饮食",
        ],
    ),
    (
        "media",
        &[
            "movie", "film", "book", "reading", "music", "podcast", "电影", "音乐", "书", "阅读",
        ],
    ),
    (
        "travel",
        &[
            "travel",
            "vacation",
            "trip",
            "destination",
            "旅行",
            "旅游",
            "目的地",
        ],
    ),
    (
        "exercise",
        &[
            "exercise", "workout", "running", "yoga", "运动", "健身", "跑步",
        ],
    ),
    (
        "learning",
        &["learn", "study", "course", "class", "学习", "课程"],
    ),
];

pub(crate) fn mentions(text: &str, cues: &[&str]) -> bool {
    let normalized = text.to_lowercase().replace('’', "'");
    let mut words = Vec::new();
    tokenize(&normalized, |word| words.push(word.to_owned()));
    cues.iter().any(|cue| {
        if !cue.is_ascii() || cue.contains(' ') {
            normalized.contains(cue)
        } else {
            words
                .iter()
                .any(|word| word == cue || word.strip_suffix('s') == Some(*cue))
        }
    })
}

pub(crate) fn topic_for_count(question: &str) -> Option<&'static Topic> {
    if !mentions(
        question,
        &[
            "how many",
            "number of",
            "count",
            "几次",
            "多少",
            "几场",
            "几个",
        ],
    ) {
        return None;
    }
    ACTIVITIES
        .iter()
        .find(|topic| mentions(question, topic.cues))
}

pub(crate) fn nonhuman_turn(object: &Object) -> bool {
    object.message.as_ref().is_some_and(|message| {
        let ignored = |role: &str| {
            matches!(
                role.to_ascii_lowercase().as_str(),
                "assistant" | "system" | "tool"
            )
        };
        ignored(&message.role) || message.details.author_id.as_deref().is_some_and(ignored)
    })
}

pub(crate) fn needs_new_claim_types(object: &Object) -> bool {
    !nonhuman_turn(object)
        && (ACTIVITIES
            .iter()
            .filter(|topic| topic.name != "baking")
            .any(|topic| occurrence_span(&object.text, topic).is_some())
            || first_person(&object.text)
                && mentions(
                    &object.text,
                    &[
                        "prefer",
                        "enjoy",
                        "like ",
                        "interested in",
                        "喜欢",
                        "偏好",
                        "感兴趣",
                    ],
                )
                && PREFERENCES
                    .iter()
                    .any(|(name, cues)| *name != "commute_audio" && mentions(&object.text, cues)))
}

pub(crate) fn preference(topic: &str) -> Option<&'static [&'static str]> {
    PREFERENCES
        .iter()
        .find_map(|(name, cues)| (*name == topic).then_some(*cues))
}

pub(crate) fn first_person(quote: &str) -> bool {
    mentions(quote, &["i", "my", "we", "our", "我", "我们"])
}

pub(crate) fn completed(quote: &str, topic: &Topic) -> bool {
    first_person(quote)
        && mentions(quote, topic.cues)
        && mentions(quote, topic.actions)
        && !mentions(
            quote,
            &[
                "will bake",
                "never baked",
                "might bake",
                "plan to",
                "would like to attend",
                "haven't attended",
                "never went",
                "didn't attend",
                "did not attend",
                "didn't go",
                "did not go",
                "want to visit",
                "will visit",
                "would like to visit",
                "计划烤",
                "打算",
                "计划去",
                "想去",
                "没烤",
                "没参加",
                "没有去",
            ],
        )
}

pub(crate) fn occurrence_span(text: &str, topic: &Topic) -> Option<(usize, usize)> {
    evidence_spans(text).find(|&(start, end)| completed(&text[start..end], topic))
}

pub(crate) fn evidence_spans(text: &str) -> impl Iterator<Item = (usize, usize)> + '_ {
    let mut start = 0;
    text.char_indices()
        .filter_map(|(offset, ch)| {
            let end = offset + ch.len_utf8();
            let decimal = ch == '.'
                && offset
                    .checked_sub(1)
                    .is_some_and(|i| text.as_bytes()[i].is_ascii_digit())
                && text.as_bytes().get(end).is_some_and(u8::is_ascii_digit);
            (matches!(ch, '\n' | '.' | '?' | '!' | '。' | '！' | '？') && !decimal).then_some(end)
        })
        .chain(std::iter::once(text.len()))
        .filter_map(move |end| {
            let line = &text[start..end];
            let first = end - line.trim_start().len();
            start = end;
            let len = line.trim().len();
            (len > 0 && len <= 560).then_some((first, first + len))
        })
}

pub(crate) fn baking_item(text: &str) -> Option<&'static str> {
    [
        ("baguette", &["baguette", "法棍"][..]),
        ("cookies", &["cookies", "cookie", "曲奇", "饼干"]),
        ("cake", &["cake", "蛋糕"]),
        ("bread", &["bread", "面包"]),
    ]
    .into_iter()
    .find_map(|(name, cues)| mentions(text, cues).then_some(name))
}

pub(crate) fn event_key(text: &str, topic: &Topic) -> Option<String> {
    if topic.name == "baking" {
        return baking_item(text).map(str::to_owned);
    }
    if topic.name != "event_attendance" {
        return None;
    }
    let tokens = text
        .split_whitespace()
        .map(|w| w.trim_matches(|c: char| !c.is_alphanumeric()))
        .filter(|word| !word.is_empty())
        .collect::<Vec<_>>();
    for i in 1..tokens.len() {
        if !matches!(
            tokens[i].to_ascii_lowercase().as_str(),
            "festival" | "fest" | "conference" | "concert"
        ) {
            continue;
        }
        let name: Vec<_> = tokens[..i]
            .iter()
            .rev()
            .take_while(|word| {
                word.chars().next().is_some_and(char::is_uppercase)
                    && !matches!(**word, "I" | "We" | "The" | "At" | "To" | "In" | "On")
            })
            .take(5)
            .copied()
            .collect();
        if !name.is_empty() {
            return Some(
                name.into_iter()
                    .rev()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .to_ascii_lowercase(),
            );
        }
    }
    None
}
