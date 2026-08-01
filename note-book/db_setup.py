import duckdb

# File paths
households_path = "tables/households.csv"
branch_path = "tables/branch.csv"
banker_path = "tables/banker.csv"

def name():
    print("hello")


name()
# Connect to DuckDB (in-memory database for now)
con = duckdb.connect()
# Create tables directly from CSVs
con.execute(f"""
CREATE OR REPLACE TABLE hhld AS  
SELECT * FROM read_csv_auto('{households_path}');
""")

con.execute(f"""
CREATE OR REPLACE TABLE branch AS
SELECT * FROM read_csv_auto('{branch_path}');
""")

con.execute(f"""
CREATE OR REPLACE TABLE banker AS
SELECT * FROM read_csv_auto('{banker_path}');
""")

# Print how many rows were loaded for each table
households_count = con.execute("SELECT COUNT(*) FROM hhld;").fetchone()[0]
branch_count = con.execute("SELECT COUNT(*) FROM branch;").fetchone()[0]
banker_count = con.execute("SELECT COUNT(*) FROM banker;").fetchone()[0]

print(f"Households table loaded with {households_count} rows")
print(f"Branch table loaded with {branch_count} rows")
print(f"Banker table loaded with {banker_count} rows")




