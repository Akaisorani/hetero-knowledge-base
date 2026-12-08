use anyhow::{Result, ensure};
use kb_engine_sdk::{read_request, write_response};
use rusqlite::{Connection, OpenFlags, params_from_iter};

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    ensure!(
        args.len() == 1,
        "SQLite plugin requires the database filename"
    );
    let request = read_request(std::io::stdin().lock())?;
    let connection = Connection::open_with_flags(&args[0], OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let mut statement = connection.prepare(&request.sql)?;
    ensure!(statement.readonly(), "plugin query must be read-only");
    let width = request.columns.len();
    ensure!(
        statement.column_count() == width.max(1),
        "unexpected result column count"
    );
    let mut cursor = statement.query(params_from_iter(request.parameters.iter()))?;
    let mut rows = Vec::new();
    while let Some(row) = cursor.next()? {
        ensure!(
            rows.len() < request.max_rows,
            "plugin result exceeds row limit"
        );
        let values = (0..width)
            .map(|index| row.get::<_, Option<i64>>(index))
            .collect::<rusqlite::Result<_>>()?;
        rows.push(values);
    }
    write_response(std::io::stdout().lock(), rows)?;
    Ok(())
}
