package com.personalfinance.tracker.data.network

import org.json.JSONException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

class SnapshotParserTest {
    private val loginJson = """
        {
          "token": "tok_123",
          "expires_at": "2026-09-01T00:00:00+00:00",
          "server_time": "2026-08-01T12:00:00+00:00",
          "household_id": "home",
          "default_currency": "AUD",
          "api_version": 1,
          "username": "alex"
        }
    """.trimIndent()

    private val snapshotJson = """
        {
          "api_version": 1,
          "server_time": "2026-08-01T12:00:00+00:00",
          "household_id": "home",
          "default_currency": "AUD",
          "initialized": true,
          "accounts": ["amex_platinum", "everyday"],
          "currencies": ["AUD", "USD"],
          "transactions": [
            {
              "transaction_id": "t1",
              "account_id": "everyday",
              "transaction_date": "2026-08-01",
              "description": "Coffee",
              "counterparty": null,
              "category_id": "dining",
              "transaction_type": "expense",
              "amount": 5.5,
              "signed_amount": -5.5,
              "currency": "AUD",
              "status": "posted",
              "source_system": "local_csv",
              "loaded_at": "2026-08-01T10:00:00+00:00"
            },
            {
              "transaction_id": "t2",
              "account_id": "everyday",
              "transaction_date": "2026-08-02",
              "description": "Salary",
              "counterparty": "Acme Pty Ltd",
              "category_id": null,
              "transaction_type": "income",
              "amount": 2500,
              "signed_amount": 2500,
              "currency": "AUD",
              "status": "posted",
              "source_system": "mobile_manual",
              "loaded_at": null
            },
            {
              "transaction_id": "t3",
              "account_id": "everyday",
              "transaction_date": "2026-08-03",
              "description": "Odd row",
              "category_id": ""
            },
            {"description": "missing id"}
          ],
          "imports": [
            {
              "file_name": "everyday/statement.csv",
              "status": "processed",
              "parser": "csv",
              "transaction_count": 2,
              "error_message": null,
              "synced_at": "2026-08-02T09:00:00+00:00"
            },
            {
              "file_name": "everyday/broken.pdf",
              "status": "needs_review",
              "parser": "pdf",
              "transaction_count": 0,
              "error_message": "Could not find a table",
              "synced_at": null
            },
            {"status": "processed"}
          ]
        }
    """.trimIndent()

    @Test
    fun parseLoginExtractsTokenAndSessionDetails() {
        val result = SnapshotParser.parseLogin(loginJson)

        assertEquals("tok_123", result.token)
        assertEquals(Instant.parse("2026-09-01T00:00:00Z").toEpochMilli(), result.expiresAt)
        assertEquals("home", result.householdId)
        assertEquals("AUD", result.defaultCurrency)
        assertEquals("2026-08-01T12:00:00+00:00", result.serverTime)
        assertEquals("alex", result.username)
    }

    @Test
    fun parseLoginUsesDefaultsAndRejectsMissingToken() {
        val minimal = SnapshotParser.parseLogin("""{"token":"only-token"}""")
        assertEquals("only-token", minimal.token)
        assertEquals("home", minimal.householdId)
        assertEquals("", minimal.defaultCurrency)
        assertEquals("", minimal.serverTime)
        assertEquals("", minimal.username)
        assertTrue(minimal.expiresAt > System.currentTimeMillis())

        assertThrows(JSONException::class.java) {
            SnapshotParser.parseLogin("""{"expires_at":"2026-09-01T00:00:00+00:00"}""")
        }
        assertThrows(JSONException::class.java) {
            SnapshotParser.parseLogin("not json")
        }
    }

    @Test
    fun parseSnapshotMapsTransactionsAndImports() {
        val snapshot = SnapshotParser.parseSnapshot(snapshotJson)

        assertEquals("2026-08-01T12:00:00+00:00", snapshot.serverTime)
        assertEquals("home", snapshot.householdId)
        assertEquals("AUD", snapshot.defaultCurrency)
        assertEquals(listOf("amex_platinum", "everyday"), snapshot.accounts)
        assertEquals(listOf("AUD", "USD"), snapshot.currencies)

        assertEquals(3, snapshot.transactions.size)
        val coffee = snapshot.transactions[0]
        assertEquals("t1", coffee.transactionId)
        assertEquals("everyday", coffee.accountId)
        assertEquals("2026-08-01", coffee.date)
        assertEquals("Coffee", coffee.description)
        assertNull(coffee.counterparty)
        assertEquals("dining", coffee.categoryId)
        assertEquals("expense", coffee.transactionType)
        assertEquals(5.5, coffee.amount, 0.0001)
        assertEquals(-5.5, coffee.signedAmount, 0.0001)
        assertEquals("AUD", coffee.currency)
        assertEquals("local_csv", coffee.sourceSystem)
        assertEquals("2026-08-01T10:00:00+00:00", coffee.loadedAt)
        assertFalse(coffee.isIncome)

        val salary = snapshot.transactions[1]
        assertEquals("t2", salary.transactionId)
        assertEquals("Acme Pty Ltd", salary.counterparty)
        assertEquals("uncategorized", salary.categoryId)
        assertEquals("income", salary.transactionType)
        assertEquals(2500.0, salary.amount, 0.0001)
        assertEquals(2500.0, salary.signedAmount, 0.0001)
        assertTrue(salary.isIncome)
        assertNull(salary.loadedAt)
        assertEquals("mobile_manual", salary.sourceSystem)

        val odd = snapshot.transactions[2]
        assertEquals("t3", odd.transactionId)
        assertEquals("uncategorized", odd.categoryId)
        assertEquals(0.0, odd.amount, 0.0001)
        assertEquals("AUD", odd.currency)
        assertEquals("expense", odd.transactionType)

        assertEquals(2, snapshot.imports.size)
        val first = snapshot.imports[0]
        assertEquals("everyday/statement.csv", first.fileName)
        assertEquals("processed", first.status)
        assertEquals(2, first.transactionCount)
        assertNull(first.errorMessage)
        assertEquals("2026-08-02T09:00:00+00:00", first.syncedAt)

        val second = snapshot.imports[1]
        assertEquals("everyday/broken.pdf", second.fileName)
        assertEquals("needs_review", second.status)
        assertEquals(0, second.transactionCount)
        assertEquals("Could not find a table", second.errorMessage)
        assertNull(second.syncedAt)
    }

    @Test
    fun parseSnapshotHandlesEmptyObject() {
        val snapshot = SnapshotParser.parseSnapshot("{}")

        assertEquals("", snapshot.serverTime)
        assertEquals("home", snapshot.householdId)
        assertEquals("AUD", snapshot.defaultCurrency)
        assertTrue(snapshot.accounts.isEmpty())
        assertTrue(snapshot.currencies.isEmpty())
        assertTrue(snapshot.transactions.isEmpty())
        assertTrue(snapshot.imports.isEmpty())
    }

    @Test
    fun stringListAndErrorHelpersRoundTrip() {
        val encoded = SnapshotParser.encodeStringList(listOf("amex_platinum", "everyday"))
        assertEquals("""["amex_platinum","everyday"]""", encoded)
        assertEquals(listOf("amex_platinum", "everyday"), SnapshotParser.decodeStringList(encoded))
        assertEquals(emptyList<String>(), SnapshotParser.decodeStringList("[]"))
        assertEquals(emptyList<String>(), SnapshotParser.decodeStringList(null))
        assertEquals(emptyList<String>(), SnapshotParser.decodeStringList(""))
        assertEquals(emptyList<String>(), SnapshotParser.decodeStringList("not json"))

        assertEquals("invalid_credentials", SnapshotParser.parseErrorCode("""{"error":"invalid_credentials","message":"Incorrect username or PIN."}"""))
        assertNull(SnapshotParser.parseErrorCode("""{"error":null}"""))
        assertNull(SnapshotParser.parseErrorCode("not json"))

        assertEquals("AUD", parseCurrencyCode(" aud "))
    }

    @Test
    fun parseExpiryHandlesOffsetsBlanksAndInvalidValues() {
        assertEquals(
            Instant.parse("2026-09-01T00:00:00Z").toEpochMilli(),
            SnapshotParser.parseExpiry("2026-09-01T10:00:00+10:00"),
        )
        assertEquals(
            Instant.parse("2026-09-01T00:00:00Z").toEpochMilli(),
            SnapshotParser.parseExpiry("2026-09-01T00:00:00Z"),
        )

        val lifetime = 29L * 24 * 3600 * 1000
        val before = System.currentTimeMillis()
        val blank = SnapshotParser.parseExpiry("")
        val garbage = SnapshotParser.parseExpiry("not-a-date")
        val after = System.currentTimeMillis()
        assertTrue(blank in (before + lifetime)..(after + lifetime))
        assertTrue(garbage in (before + lifetime)..(after + lifetime))
    }
}
