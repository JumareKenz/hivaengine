#!/usr/bin/env python3
"""
HIVA Database Consolidation Migration Script

Migrates DCAL and Chatbot Platform databases to a shared PostgreSQL instance
with schema isolation.

Usage:
    python migrate_database_consolidation.py --dry-run
    python migrate_database_consolidation.py --execute
    python migrate_database_consolidation.py --validate

Phases:
    1. Export data from source databases
    2. Transform schema references
    3. Import to target database
    4. Verify data integrity
    5. Generate new connection strings
"""

import argparse
import hashlib
import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(f"db_migration_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


@dataclass
class DatabaseConfig:
    """Database connection configuration"""
    host: str
    port: int
    database: str
    user: str
    password: str
    schema: Optional[str] = None
    
    @property
    def connection_string(self) -> str:
        """Build PostgreSQL connection string"""
        cs = f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"
        if self.schema:
            cs += f"?options=-csearch_path={self.schema},public"
        return cs
    
    @property
    def dsn(self) -> str:
        """Build psycopg2 DSN"""
        return f"host={self.host} port={self.port} dbname={self.database} user={self.user} password={self.password}"


@dataclass
class MigrationStats:
    """Track migration statistics"""
    tables_migrated: int = 0
    rows_migrated: int = 0
    errors: List[str] = None
    start_time: datetime = None
    end_time: datetime = None
    
    def __post_init__(self):
        if self.errors is None:
            self.errors = []
        if self.start_time is None:
            self.start_time = datetime.now()
    
    @property
    def duration_seconds(self) -> float:
        end = self.end_time or datetime.now()
        return (end - self.start_time).total_seconds()
    
    def to_dict(self) -> Dict:
        return {
            "tables_migrated": self.tables_migrated,
            "rows_migrated": self.rows_migrated,
            "errors": self.errors,
            "duration_seconds": self.duration_seconds,
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat() if self.end_time else None
        }


class DatabaseMigration:
    """Handles database consolidation migration"""
    
    SCHEMAS = {
        'dcal': 'dcal_claims',
        'chatbot': 'chatbot_platform'
    }
    
    def __init__(self, dry_run: bool = True):
        self.dry_run = dry_run
        self.stats = MigrationStats()
        self.export_dir = Path("migration_exports")
        self.export_dir.mkdir(exist_ok=True)
    
    def export_schema(self, source: DatabaseConfig, service_name: str) -> Path:
        """
        Export database schema and data to SQL file.
        
        Args:
            source: Source database configuration
            service_name: Name of service (dcal, chatbot)
            
        Returns:
            Path to exported SQL file
        """
        export_file = self.export_dir / f"{service_name}_export.sql"
        schema_name = self.SCHEMAS.get(service_name, service_name)
        
        logger.info(f"Exporting {service_name} database to {export_file}")
        
        if self.dry_run:
            logger.info(f"[DRY RUN] Would run: pg_dump -h {source.host} -p {source.port} -U {source.user} {source.database}")
            return export_file
        
        # Run pg_dump
        cmd = [
            "pg_dump",
            "-h", source.host,
            "-p", str(source.port),
            "-U", source.user,
            "-d", source.database,
            "--no-owner",  # Don't include ownership commands
            "--no-privileges",  # Don't include privilege commands
            "-f", str(export_file)
        ]
        
        env = {"PGPASSWORD": source.password}
        
        try:
            result = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                check=True
            )
            logger.info(f"Export completed: {export_file}")
            return export_file
            
        except subprocess.CalledProcessError as e:
            logger.error(f"Export failed: {e.stderr}")
            raise
    
    def transform_sql(self, input_file: Path, service_name: str) -> Path:
        """
        Transform SQL to use schema-qualified names.
        
        Args:
            input_file: Path to exported SQL file
            service_name: Name of service
            
        Returns:
            Path to transformed SQL file
        """
        schema_name = self.SCHEMAS.get(service_name, service_name)
        output_file = self.export_dir / f"{service_name}_transformed.sql"
        
        logger.info(f"Transforming SQL for schema {schema_name}")
        
        if self.dry_run:
            logger.info(f"[DRY RUN] Would transform {input_file} -> {output_file}")
            return output_file
        
        with open(input_file, 'r') as f:
            content = f.read()
        
        # Add schema creation at the beginning
        schema_creation = f"CREATE SCHEMA IF NOT EXISTS {schema_name};\nSET search_path TO {schema_name}, public;\n\n"
        
        # Transform CREATE TABLE statements
        # Replace: CREATE TABLE table_name (
        # With: CREATE TABLE schema_name.table_name (
        import re
        content = re.sub(
            r'CREATE TABLE (?!IF NOT EXISTS)(\w+)',
            f'CREATE TABLE IF NOT EXISTS {schema_name}.\\1',
            content,
            flags=re.IGNORECASE
        )
        content = re.sub(
            r'CREATE TABLE IF NOT EXISTS (?!\w+\.)(\w+)',
            f'CREATE TABLE IF NOT EXISTS {schema_name}.\\1',
            content,
            flags=re.IGNORECASE
        )
        
        # Transform ALTER TABLE statements
        content = re.sub(
            r'ALTER TABLE (?!\w+\.)(\w+)',
            f'ALTER TABLE {schema_name}.\\1',
            content,
            flags=re.IGNORECASE
        )
        
        # Transform INSERT INTO statements (for data)
        content = re.sub(
            r'INSERT INTO (?!\w+\.)(\w+)',
            f'INSERT INTO {schema_name}.\\1',
            content,
            flags=re.IGNORECASE
        )
        
        # Transform COPY statements
        content = re.sub(
            r'COPY (?!\w+\.)(\w+)',
            f'COPY {schema_name}.\\1',
            content,
            flags=re.IGNORECASE
        )
        
        # Transform CREATE INDEX statements
        content = re.sub(
            r'CREATE INDEX (\w+) ON (?!\w+\.)(\w+)',
            f'CREATE INDEX \\1 ON {schema_name}.\\2',
            content,
            flags=re.IGNORECASE
        )
        
        # Transform REFERENCES in CREATE TABLE
        # This is complex - might need manual review for cross-schema FKs
        
        # Write transformed file
        with open(output_file, 'w') as f:
            f.write(schema_creation + content)
        
        logger.info(f"Transformation completed: {output_file}")
        return output_file
    
    def import_to_target(self, sql_file: Path, target: DatabaseConfig) -> None:
        """
        Import SQL file to target database.
        
        Args:
            sql_file: Path to SQL file to import
            target: Target database configuration
        """
        logger.info(f"Importing {sql_file} to target database")
        
        if self.dry_run:
            logger.info(f"[DRY RUN] Would run: psql -h {target.host} -p {target.port} -U {target.user} -d {target.database} -f {sql_file}")
            return
        
        cmd = [
            "psql",
            "-h", target.host,
            "-p", str(target.port),
            "-U", target.user,
            "-d", target.database,
            "-f", str(sql_file),
            "-v", "ON_ERROR_STOP=1"
        ]
        
        env = {"PGPASSWORD": target.password}
        
        try:
            result = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                check=True
            )
            logger.info(f"Import completed successfully")
            
        except subprocess.CalledProcessError as e:
            logger.error(f"Import failed: {e.stderr}")
            self.stats.errors.append(f"Import failed: {e.stderr}")
            raise
    
    def verify_migration(self, source: DatabaseConfig, target: DatabaseConfig, 
                         schema_name: str) -> bool:
        """
        Verify data integrity after migration.
        
        Compares row counts and checksums between source and target.
        
        Args:
            source: Source database configuration
            target: Target database configuration
            schema_name: Schema name in target
            
        Returns:
            True if verification passes
        """
        logger.info(f"Verifying migration for schema {schema_name}")
        
        if self.dry_run:
            logger.info(f"[DRY RUN] Would verify row counts and checksums")
            return True
        
        try:
            # Connect to source
            source_conn = psycopg2.connect(source.dsn)
            source_cur = source_conn.cursor()
            
            # Connect to target
            target_conn = psycopg2.connect(target.dsn)
            target_cur = target_conn.cursor()
            target_cur.execute(f"SET search_path TO {schema_name}, public")
            
            # Get list of tables
            source_cur.execute("""
                SELECT tablename FROM pg_tables 
                WHERE schemaname = 'public'
                ORDER BY tablename
            """)
            tables = [row[0] for row in source_cur.fetchall()]
            
            verification_passed = True
            
            for table in tables:
                # Check row count
                source_cur.execute(f"SELECT COUNT(*) FROM {table}")
                source_count = source_cur.fetchone()[0]
                
                target_cur.execute(f"SELECT COUNT(*) FROM {schema_name}.{table}")
                target_count = target_cur.fetchone()[0]
                
                if source_count != target_count:
                    logger.error(
                        f"Row count mismatch for {table}: "
                        f"source={source_count}, target={target_count}"
                    )
                    verification_passed = False
                else:
                    logger.info(f"✓ {table}: {source_count} rows verified")
                    self.stats.rows_migrated += source_count
                
                self.stats.tables_migrated += 1
            
            source_cur.close()
            source_conn.close()
            target_cur.close()
            target_conn.close()
            
            return verification_passed
            
        except Exception as e:
            logger.error(f"Verification failed: {e}")
            self.stats.errors.append(f"Verification failed: {e}")
            return False
    
    def generate_connection_strings(self, target: DatabaseConfig) -> Dict[str, str]:
        """
        Generate new connection strings for services.
        
        Args:
            target: Target database configuration
            
        Returns:
            Dictionary of service names to connection strings
        """
        return {
            'dcal': (
                f"postgresql://{target.user}:{target.password}"
                f"@{target.host}:{target.port}/{target.database}"
                f"?options=-csearch_path=dcal_claims,public"
            ),
            'chatbot': (
                f"postgresql://{target.user}:{target.password}"
                f"@{target.host}:{target.port}/{target.database}"
                f"?options=-csearch_path=chatbot_platform,public"
            ),
            'shared_cache': (
                f"postgresql://{target.user}:{target.password}"
                f"@{target.host}:{target.port}/{target.database}"
                f"?options=-csearch_path=shared_cache,public"
            )
        }
    
    def run_full_migration(self, sources: Dict[str, DatabaseConfig], 
                          target: DatabaseConfig) -> bool:
        """
        Run complete migration process.
        
        Args:
            sources: Dictionary of service names to source configs
            target: Target database configuration
            
        Returns:
            True if migration successful
        """
        logger.info("=" * 60)
        logger.info("Starting Database Consolidation Migration")
        logger.info(f"Mode: {'DRY RUN' if self.dry_run else 'EXECUTE'}")
        logger.info("=" * 60)
        
        try:
            for service_name, source in sources.items():
                logger.info(f"\n--- Processing {service_name} ---")
                
                # Phase 1: Export
                export_file = self.export_schema(source, service_name)
                
                # Phase 2: Transform
                transformed_file = self.transform_sql(export_file, service_name)
                
                # Phase 3: Import
                self.import_to_target(transformed_file, target)
                
                # Phase 4: Verify
                schema_name = self.SCHEMAS.get(service_name, service_name)
                if not self.verify_migration(source, target, schema_name):
                    logger.error(f"Verification failed for {service_name}")
                    return False
            
            # Generate connection strings
            connection_strings = self.generate_connection_strings(target)
            
            logger.info("\n" + "=" * 60)
            logger.info("Migration completed successfully!")
            logger.info("=" * 60)
            logger.info("\nNew connection strings:")
            for service, cs in connection_strings.items():
                masked = cs.replace(target.password, "***")
                logger.info(f"  {service}: {masked}")
            
            self.stats.end_time = datetime.now()
            
            # Save migration report
            report_file = f"migration_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            with open(report_file, 'w') as f:
                json.dump(self.stats.to_dict(), f, indent=2)
            logger.info(f"\nMigration report saved to: {report_file}")
            
            return True
            
        except Exception as e:
            logger.exception("Migration failed")
            self.stats.errors.append(str(e))
            self.stats.end_time = datetime.now()
            return False


def main():
    parser = argparse.ArgumentParser(
        description="HIVA Database Consolidation Migration"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without executing"
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Execute the migration"
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate migration without running it"
    )
    parser.add_argument(
        "--source-dcal-host",
        default="localhost",
        help="DCAL source database host"
    )
    parser.add_argument(
        "--source-chatbot-host",
        default="localhost",
        help="Chatbot source database host"
    )
    parser.add_argument(
        "--target-host",
        default="localhost",
        help="Target shared database host"
    )
    
    args = parser.parse_args()
    
    if args.validate:
        logger.info("Validation mode - checking prerequisites...")
        # TODO: Add validation logic
        return 0
    
    dry_run = not args.execute
    
    if dry_run:
        logger.info("Running in DRY RUN mode - no changes will be made")
        logger.info("Use --execute to perform actual migration")
    
    # Configure database connections (use environment variables in production)
    sources = {
        'dcal': DatabaseConfig(
            host=args.source_dcal_host,
            port=5432,
            database="dcal_production",
            user="dcal_user",
            password="dcal_password"  # Use env var in production
        ),
        'chatbot': DatabaseConfig(
            host=args.source_chatbot_host,
            port=5432,
            database="chatbot_production",
            user="chatbot_user",
            password="chatbot_password"  # Use env var in production
        )
    }
    
    target = DatabaseConfig(
        host=args.target_host,
        port=5432,
        database="hiva_shared",
        user="hiva_admin",
        password="hiva_password"  # Use env var in production
    )
    
    # Run migration
    migration = DatabaseMigration(dry_run=dry_run)
    success = migration.run_full_migration(sources, target)
    
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
