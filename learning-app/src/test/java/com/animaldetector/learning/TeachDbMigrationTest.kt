package com.animaldetector.learning

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.sql.DriverManager

/**
 * TeachDb v1 → v2 migration (teach on demand, SPEC §14), exercised
 * against the REAL schema SQL TeachDb ships — the CREATE statements
 * and MIGRATION_1_TO_2 constants — driven through JDBC SQLite,
 * since SQLiteOpenHelper itself is Android-side. The fixture is a
 * genuine v1-shaped database built from the shipped v1 CREATE.
 */
class TeachDbMigrationTest {

    private fun tempDb(tag: String): File {
        val f = File.createTempFile("teachdb-$tag-", ".db")
        f.deleteOnExit()
        return f
    }

    private fun columns(dbFile: File, table: String): List<String> {
        DriverManager.getConnection("jdbc:sqlite:${dbFile.absolutePath}").use { conn ->
            conn.createStatement().use { st ->
                val rs = st.executeQuery("PRAGMA table_info($table)")
                val out = mutableListOf<String>()
                while (rs.next()) out.add(rs.getString("name"))
                return out
            }
        }
    }

    @Test fun migrationPreservesRowsAndDefaultsRequestedToZero() {
        val file = tempDb("v1fixture")
        DriverManager.getConnection("jdbc:sqlite:${file.absolutePath}").use { conn ->
            conn.createStatement().use { st ->
                // A genuine v1 database: the shipped v1 CREATEs.
                st.execute(TeachDb.CREATE_QUESTIONS_V1_SQL)
                st.execute(TeachDb.CREATE_STATE_SQL)
                assertFalse(columns(file, "questions").contains("requested"))
                st.execute(
                    "INSERT INTO questions(question_id, captured_at, confidence, " +
                        "meta_json, sealed_path, state, answer_attempts, last_error, " +
                        "withdrawn, pairing_fingerprint, received_at) VALUES(" +
                        "'uncertain_20261027-081500_0.31', '2026-10-27T08:15:00', 0.31, " +
                        "'{\"meta\":1}', '/teach/uncertain_20261027-081500_0.31.sealed', " +
                        "'ready', 0, NULL, 0, 'fp-abc', 123456)")
                st.execute(
                    "INSERT INTO teach_state(key, value) VALUES('queue_awaiting', '3')")

                // The migration TeachDb.onUpgrade runs for 1 → 2.
                for (sql in TeachDb.MIGRATION_1_TO_2) st.execute(sql)

                val rs = st.executeQuery(
                    "SELECT question_id, captured_at, confidence, state, " +
                        "pairing_fingerprint, received_at, requested FROM questions")
                assertTrue(rs.next())
                assertEquals("uncertain_20261027-081500_0.31", rs.getString("question_id"))
                assertEquals("2026-10-27T08:15:00", rs.getString("captured_at"))
                assertEquals(0.31, rs.getDouble("confidence"), 0.0001)
                assertEquals("ready", rs.getString("state"))
                assertEquals("fp-abc", rs.getString("pairing_fingerprint"))
                assertEquals(123456L, rs.getLong("received_at"))
                // The one new fact about an old row: it is NOT a
                // requested picture.
                assertEquals(0, rs.getInt("requested"))
                assertFalse(rs.next())
                // teach_state is untouched by the migration.
                val rs2 = st.executeQuery(
                    "SELECT value FROM teach_state WHERE key='queue_awaiting'")
                assertTrue(rs2.next())
                assertEquals("3", rs2.getString(1))
            }
        }
    }

    @Test fun requestedColumnRoundTrips() {
        val file = tempDb("v2")
        DriverManager.getConnection("jdbc:sqlite:${file.absolutePath}").use { conn ->
            conn.createStatement().use { st ->
                // Fresh installs create the v2 shape directly.
                st.execute(TeachDb.CREATE_QUESTIONS_SQL)
                assertTrue(columns(file, "questions").contains("requested"))
                st.execute(
                    "INSERT INTO questions(question_id, state, requested) " +
                        "VALUES('requested_20261027-210500', 'ready', 1)")
                st.execute(
                    "INSERT INTO questions(question_id, state) " +
                        "VALUES('uncertain_20261027-081500_0.31', 'ready')")
                val rs = st.executeQuery(
                    "SELECT question_id, requested FROM questions ORDER BY question_id")
                assertTrue(rs.next())
                assertEquals("requested_20261027-210500", rs.getString(1))
                assertEquals(1, rs.getInt(2))
                assertTrue(rs.next())
                assertEquals(0, rs.getInt(2)) // default for ordinary questions
            }
        }
    }

    @Test fun requestStateKeysRoundTripInTeachState() {
        // The outstanding request persists as teach_state key/value
        // rows (the statePut/stateGet shapes) under TeachDb's keys.
        val file = tempDb("state")
        DriverManager.getConnection("jdbc:sqlite:${file.absolutePath}").use { conn ->
            conn.createStatement().use { st ->
                st.execute(TeachDb.CREATE_STATE_SQL)
                // Bound parameters, like the app's ContentValues —
                // note text contains apostrophes ("didn't").
                fun put(key: String, value: String?) {
                    if (value == null) {
                        conn.prepareStatement("DELETE FROM teach_state WHERE key=?").use { ps ->
                            ps.setString(1, key)
                            ps.executeUpdate()
                        }
                    } else {
                        conn.prepareStatement(
                            "INSERT OR REPLACE INTO teach_state(key, value) VALUES(?, ?)"
                        ).use { ps ->
                            ps.setString(1, key)
                            ps.setString(2, value)
                            ps.executeUpdate()
                        }
                    }
                }
                fun get(key: String): String? {
                    conn.prepareStatement("SELECT value FROM teach_state WHERE key=?").use { ps ->
                        ps.setString(1, key)
                        val rs = ps.executeQuery()
                        return if (rs.next()) rs.getString(1) else null
                    }
                }
                put(TeachDb.KEY_REQUEST_ID, "req-abc-123")
                put(TeachDb.KEY_REQUEST_AT_MS, "1760000000000")
                put(TeachDb.KEY_REQUEST_QUESTION_ID, null) // not linked yet
                assertEquals("req-abc-123", get(TeachDb.KEY_REQUEST_ID))
                assertEquals("1760000000000", get(TeachDb.KEY_REQUEST_AT_MS))
                assertEquals(null, get(TeachDb.KEY_REQUEST_QUESTION_ID))
                // The `sent` link lands; clearing removes all three.
                put(TeachDb.KEY_REQUEST_QUESTION_ID, "requested_20261027-210500")
                assertEquals("requested_20261027-210500", get(TeachDb.KEY_REQUEST_QUESTION_ID))
                put(TeachDb.KEY_REQUEST_ID, null)
                put(TeachDb.KEY_REQUEST_AT_MS, null)
                put(TeachDb.KEY_REQUEST_QUESTION_ID, null)
                assertEquals(null, get(TeachDb.KEY_REQUEST_ID))
                // The outcome note uses the same table.
                put(TeachDb.KEY_REQUEST_NOTE, TeachLogic.REQUEST_TIMEOUT_NOTE)
                assertEquals(TeachLogic.REQUEST_TIMEOUT_NOTE, get(TeachDb.KEY_REQUEST_NOTE))
            }
        }
    }

    @Test fun dbVersionIsTwo() {
        assertEquals(2, TeachDb.DB_VERSION)
        assertEquals(
            listOf("ALTER TABLE questions ADD COLUMN requested INTEGER NOT NULL DEFAULT 0"),
            TeachDb.MIGRATION_1_TO_2)
    }
}
