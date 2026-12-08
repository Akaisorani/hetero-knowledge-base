use std::collections::BTreeMap;

use anyhow::{Result, bail, ensure};
use datafusion::sql::sqlparser::{
    dialect::GenericDialect,
    tokenizer::{Location, Token, TokenWithSpan, Tokenizer},
};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) enum Argument {
    Column(String, String),
    Text(String),
    Integer(i64),
    Vector(Vec<u32>),
    Parameter(usize),
    Null,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) struct Graph {
    pub source: String,
    pub target: String,
    pub source_label: String,
    pub target_label: String,
    pub edge: String,
    pub edge_alias: Option<String>,
    pub reverse: bool,
    pub path: Option<(String, usize)>,
    pub keys: Vec<(String, String, Argument)>,
    pub columns: Vec<(Projection, String)>,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) enum Projection {
    Property(String, String),
    Length(String),
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) enum Clause {
    Vector {
        index: String,
        text: bool,
        input: Argument,
        k: usize,
    },
    Graph {
        name: String,
        pattern: Graph,
    },
}

pub(super) struct Relation {
    pub clause: Clause,
    pub lateral: bool,
}

struct Parser<'a> {
    tokens: &'a [TokenWithSpan],
    position: usize,
}

impl Parser<'_> {
    fn peek(&self, text: &str) -> bool {
        self.tokens
            .get(self.position)
            .is_some_and(|at| matches(&at.token, text))
    }

    fn take(&mut self, text: &str) -> bool {
        let matched = self.peek(text);
        self.position += usize::from(matched);
        matched
    }

    fn next(&mut self) -> Result<&Token> {
        let at = self
            .tokens
            .get(self.position)
            .ok_or_else(|| anyhow::anyhow!("unexpected end of clause"))?;
        self.position += 1;
        Ok(&at.token)
    }

    fn expect(&mut self, text: &str) -> Result<()> {
        ensure!(self.take(text), "expected {text}");
        Ok(())
    }

    fn identifier(&mut self) -> Result<String> {
        match self.next()? {
            Token::Word(word) if word.quote_style.is_some() => Ok(word.value.clone()),
            Token::Word(word) => Ok(word.value.to_ascii_lowercase()),
            _ => bail!("expected an identifier"),
        }
    }

    fn name(&mut self) -> Result<String> {
        let mut names = vec![self.identifier()?];
        while self.take(".") {
            names.push(self.identifier()?);
        }
        ensure!(names.len() <= 3, "qualified name has too many parts");
        Ok(names.join("."))
    }

    fn property(&mut self) -> Result<(String, String)> {
        let alias = self.identifier()?;
        self.expect(".")?;
        Ok((alias, self.identifier()?))
    }

    fn positive(&mut self, max: usize) -> Result<usize> {
        let value = self
            .next()?
            .to_string()
            .parse::<usize>()
            .unwrap_or_default();
        ensure!(
            (1..=max).contains(&value),
            "expected an integer from 1 to {max}"
        );
        Ok(value)
    }

    fn argument(&mut self) -> Result<Argument> {
        if self.take("NULL") {
            return Ok(Argument::Null);
        }
        if self.take("ARRAY") {
            self.expect("[")?;
            let mut values = Vec::new();
            loop {
                let number = self.number::<f32>()?;
                ensure!(number.is_finite(), "vector elements must be finite");
                values.push(number.to_bits());
                ensure!(
                    values.len() <= 4096,
                    "vector literal exceeds dimension limit"
                );
                if !self.take(",") {
                    break;
                }
            }
            self.expect("]")?;
            return Ok(Argument::Vector(values));
        }
        match self.tokens.get(self.position).map(|at| &at.token) {
            Some(Token::SingleQuotedString(value)) => {
                self.position += 1;
                Ok(Argument::Text(value.clone()))
            }
            Some(Token::Placeholder(value)) => {
                self.position += 1;
                let index = value
                    .strip_prefix('$')
                    .unwrap_or_default()
                    .parse::<usize>()
                    .unwrap_or_default();
                ensure!(
                    (1..=1024).contains(&index),
                    "expected a parameter $1..$1024"
                );
                Ok(Argument::Parameter(index - 1))
            }
            Some(Token::Number(..) | Token::Minus) => Ok(Argument::Integer(self.number()?)),
            _ => {
                let (alias, name) = self.property()?;
                Ok(Argument::Column(alias, name))
            }
        }
    }

    fn number<T: std::str::FromStr>(&mut self) -> Result<T> {
        let negative = self.take("-");
        if let Token::Number(value, false) = self.next()? {
            let value = if negative {
                format!("-{value}")
            } else {
                value.clone()
            };
            return value
                .parse()
                .map_err(|_| anyhow::anyhow!("invalid numeric literal"));
        }
        bail!("expected a numeric literal")
    }

    fn vector(&mut self) -> Result<Clause> {
        let index = self.name()?;
        self.expect("QUERY")?;
        let text = self.take("TEXT");
        if !text {
            self.expect("VECTOR")?;
        }
        self.expect("(")?;
        let input = self.argument()?;
        self.expect(")")?;
        self.expect("TOP")?;
        let k = self.positive(100)?;
        Ok(Clause::Vector {
            index,
            text,
            input,
            k,
        })
    }

    fn vertex(&mut self) -> Result<(String, String)> {
        self.expect("(")?;
        let alias = self.identifier()?;
        self.expect(":")?;
        let label = self.identifier()?;
        self.expect(")")?;
        Ok((alias, label))
    }

    fn graph(&mut self) -> Result<Clause> {
        let name = self.name()?;
        self.expect("MATCH")?;
        let path = if self.peek("(") {
            None
        } else {
            let alias = self.identifier()?;
            self.expect("=")?;
            self.expect("ANY")?;
            self.expect("SHORTEST")?;
            Some(alias)
        };
        let (source, source_label) = self.vertex()?;
        let reverse = self.take("<");
        self.expect("-")?;
        self.expect("[")?;
        let edge_alias = if self.peek(":") {
            None
        } else {
            Some(self.identifier()?)
        };
        self.expect(":")?;
        let edge = self.identifier()?;
        self.expect("]")?;
        self.expect(if reverse { "-" } else { "->" })?;
        let path = if let Some(alias) = path {
            self.expect("{")?;
            self.expect("1")?;
            self.expect(",")?;
            let depth = self.positive(8)?;
            self.expect("}")?;
            Some((alias, depth))
        } else {
            None
        };
        let (target, target_label) = self.vertex()?;
        self.expect("WHERE")?;
        let mut keys = Vec::new();
        loop {
            let (variable, property) = self.property()?;
            self.expect("=")?;
            keys.push((variable, property, self.argument()?));
            if !self.take("AND") {
                break;
            }
            ensure!(
                keys.len() < 2,
                "at most two endpoint key bindings are supported"
            );
        }
        self.expect("COLUMNS")?;
        self.expect("(")?;
        let mut columns = Vec::new();
        loop {
            let projection = if self.take("PATH_LENGTH") {
                self.expect("(")?;
                let path = self.identifier()?;
                self.expect(")")?;
                Projection::Length(path)
            } else {
                let (variable, property) = self.property()?;
                Projection::Property(variable, property)
            };
            self.expect("AS")?;
            columns.push((projection, self.identifier()?));
            ensure!(
                columns.len() <= 32,
                "GRAPH_TABLE supports at most 32 projected columns"
            );
            if !self.take(",") {
                break;
            }
        }
        self.expect(")")?;
        Ok(Clause::Graph {
            name,
            pattern: Graph {
                source,
                target,
                source_label,
                target_label,
                edge,
                edge_alias,
                reverse,
                path,
                keys,
                columns,
            },
        })
    }
}

fn matches(token: &Token, text: &str) -> bool {
    match token {
        Token::Word(word) => word.quote_style.is_none() && word.value.eq_ignore_ascii_case(text),
        Token::SingleQuotedString(_) | Token::DoubleQuotedString(_) => false,
        other => other.to_string() == text,
    }
}

pub(super) fn extract(sql: &str) -> Result<(String, BTreeMap<String, Relation>)> {
    let tokens = Tokenizer::new(&GenericDialect, sql)
        .tokenize_with_location()?
        .into_iter()
        .filter(|at| !matches!(at.token, Token::Whitespace(_)))
        .collect::<Vec<_>>();
    let mut lines = vec![0];
    lines.extend(sql.match_indices('\n').map(|(index, _)| index + 1));
    let offset = |location: Location| -> usize {
        let line = lines[location.line as usize - 1];
        let same_line = &sql[line..];
        line + same_line
            .char_indices()
            .nth(location.column as usize - 1)
            .map(|(index, _)| index)
            .unwrap_or(same_line.len())
    };
    let mut relations = BTreeMap::new();
    let mut rewritten = String::new();
    let mut copied = 0;
    let mut i = 1;
    while i + 1 < tokens.len() {
        let vector = matches(&tokens[i].token, "VECTOR_TABLE");
        let graph = matches(&tokens[i].token, "GRAPH_TABLE");
        let previous = &tokens[i - 1].token;
        let lateral = matches(previous, "LATERAL");
        if !(vector || graph)
            || !matches(&tokens[i + 1].token, "(")
            || !(lateral || matches(previous, "FROM") || matches(previous, "JOIN"))
        {
            i += 1;
            continue;
        }
        let start = tokens[i - usize::from(lateral)].span.start;
        let mut parser = Parser {
            tokens: &tokens,
            position: i + 2,
        };
        let result = (|| {
            let clause = if vector {
                parser.vector()?
            } else {
                parser.graph()?
            };
            parser.expect(")")?;
            ensure!(parser.peek("AS"), "extension relations require AS alias");
            Ok::<_, anyhow::Error>(clause)
        })()
        .map_err(|error| {
            anyhow::anyhow!(
                "multimodal SQL at line {}, column {}: {error}",
                start.line,
                start.column
            )
        })?;
        let marker = format!("__kb_relation_{}", uuid::Uuid::new_v4().simple());
        rewritten.push_str(&sql[copied..offset(start)]);
        rewritten.push_str(&marker);
        copied = offset(tokens[parser.position - 1].span.end);
        relations.insert(
            marker,
            Relation {
                clause: result,
                lateral,
            },
        );
        i = parser.position;
    }
    rewritten.push_str(&sql[copied..]);
    Ok((rewritten, relations))
}
