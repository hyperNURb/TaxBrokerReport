#include "parsers/normalized_csv_parser.hpp"
#include <gtest/gtest.h>
#include <string>
using namespace taxbroker;
namespace {
const std::string header =
    "datetime,date,category,type,asset_class,name,symbol,shares,price,amount,fee,tax,currency,"
    "original_amount,original_currency,fx_rate,description,transaction_id,adapter_broker\n";
const std::string buy = "2024-01-02T10:00:00Z,2024-01-02,TRADING,BUY,STOCK,Synthetic "
                        "Share,XX0000000001,2,10,-20,,,EUR,,,,,synthetic-buy,trading212-v1\n";
} // namespace
TEST(NormalizedCsvParser, RebindsAllTradeSourceAndEvidenceNamespaces) {
    auto parsed = NormalizedCsvParser{Broker::Trading212}.parse(header + buy, "adapter.csv", 3);
    ASSERT_TRUE(parsed.mDiagnostics.empty());
    EXPECT_EQ(parsed.mBroker, Broker::Trading212);
    ASSERT_EQ(parsed.mStatement.mTradeInstruments.size(), 1U);
    const auto& trade = parsed.mStatement.mTradeInstruments[0].mTransactions.at(0);
    EXPECT_EQ(primarySource(trade.mMetadata).mBroker, Broker::Trading212);
    EXPECT_EQ(primarySource(trade.mMetadata).mSourceRow, 2U);
    EXPECT_EQ(trade.mUnitEvidence.at(0).mSource.mBroker, Broker::Trading212);
    EXPECT_EQ(trade.mInstrumentEvidence.at(0).mSource.mBroker, Broker::Trading212);
    EXPECT_EQ(trade.mUnits, 2 * UNITS_SCALE);
}
TEST(NormalizedCsvParser, RejectsWrongBrokerMarkerAndTruncatedCsvWithoutEvents) {
    for (const auto& text : {header + buy, header + "bad,row\n"})
    {
        auto parsed = NormalizedCsvParser{Broker::Revolut}.parse(text, "adapter.csv", 0);
        EXPECT_TRUE(parsed.mStatement.mTradeInstruments.empty());
        ASSERT_FALSE(parsed.mDiagnostics.empty());
        EXPECT_EQ(parsed.mDiagnostics[0].mSeverity, DiagnosticSeverity::Error);
    }
}
TEST(NormalizedCsvParser, NeverLabelsCashInterestAsTradeRepublicPayer) {
    std::string interest = "2024-01-02T10:00:00Z,2024-01-02,CASH,INTEREST_PAYMENT,UNKNOWN,"
                           "Synthetic interest,,,,1,,,EUR,,,,,synthetic-interest,trading212-v1\n";
    auto parsed =
        NormalizedCsvParser{Broker::Trading212}.parse(header + interest, "adapter.csv", 0);
    ASSERT_FALSE(parsed.mStatement.mInterestInstruments.empty());
    const auto& tx = parsed.mStatement.mInterestInstruments[0].mTransactions.at(0);
    EXPECT_EQ(tx.mPayerList, "T212");
    EXPECT_EQ(primarySource(tx.mMetadata).mBroker, Broker::Trading212);
}

TEST(NormalizedCsvParser, KeepsWithholdingCurrencyIndependentOfGrossCurrency) {
    const std::string extended =
        "datetime,date,category,type,asset_class,name,symbol,shares,price,amount,fee,tax,currency,"
        "original_amount,original_currency,fx_rate,description,transaction_id,adapter_broker,"
        "adapter_tax_currency\n";
    const std::string payment =
        "2024-01-02T10:00:00Z,2024-01-02,CASH,DIVIDEND,STOCK,Synthetic "
        "Share,XX0000000001,,,10,,-2,USD,,,,,synthetic-income,trading212-v1,EUR\n";
    const auto parsed =
        NormalizedCsvParser{Broker::Trading212}.parse(extended + payment, "adapter.csv", 0);
    ASSERT_TRUE(parsed.mDiagnostics.empty());
    const auto& tx = parsed.mStatement.mDividendInstruments.at(0).mTransactions.at(0);
    EXPECT_EQ(tx.mCurrency, Currency::USD);
    EXPECT_EQ(tx.mTaxCurrency, Currency::EUR);
    EXPECT_EQ(tx.mGrossAmount, 100000);
    EXPECT_EQ(tx.mTaxPaid, 20000);
}

TEST(NormalizedCsvParser, RejectsInvalidExplicitTaxCurrencyBeforeReturningAnyEvents) {
    const std::string extended =
        "datetime,date,category,type,asset_class,name,symbol,shares,price,amount,fee,tax,currency,"
        "original_amount,original_currency,fx_rate,description,transaction_id,adapter_broker,"
        "adapter_tax_currency\n";
    const std::string payment =
        "2024-01-02T10:00:00Z,2024-01-02,CASH,DIVIDEND,STOCK,Synthetic "
        "Share,XX0000000001,,,10,,-2,USD,,,,,synthetic-income,trading212-v1,INVALID\n";
    const auto parsed =
        NormalizedCsvParser{Broker::Trading212}.parse(extended + payment, "adapter.csv", 0);
    EXPECT_TRUE(parsed.mStatement.mDividendInstruments.empty());
    ASSERT_FALSE(parsed.mDiagnostics.empty());
    EXPECT_EQ(parsed.mDiagnostics[0].mSeverity, DiagnosticSeverity::Error);
}

TEST(NormalizedCsvParser, KnownIncomeBlockerDoesNotMasqueradeAsMissingCapitalHistory) {
    const std::string extended = "datetime,date,category,type,asset_class,name,symbol,shares,price,"
                                 "amount,fee,tax,currency,original_amount,original_currency,fx_"
                                 "rate,description,transaction_id,adapter_broker,adapter_scope\n";
    const std::string pending =
        "2024-01-02T10:00:00Z,2024-01-02,CASH,ADAPTER_REVIEW_REQUIRED,UNKNOWN,Synthetic "
        "income,,,,,,,,,,,,synthetic-pending,trading212-v1,income\n";
    const auto parsed =
        NormalizedCsvParser{Broker::Trading212}.parse(extended + pending, "adapter.csv", 0);
    ASSERT_FALSE(parsed.mDiagnostics.empty());
    EXPECT_EQ(parsed.mDiagnostics[0].mSeverity, DiagnosticSeverity::Error);
    EXPECT_EQ(parsed.mDiagnostics[0].mRowKind, ParsedRowKind::IncomeTax);
}

TEST(NormalizedCsvParser, VersionTwoCannotLoseRequiredMetadataColumns) {
    const std::string version2 =
        "2024-01-02T10:00:00Z,2024-01-02,TRADING,BUY,STOCK,Synthetic "
        "Share,XX0000000001,2,10,-20,,,EUR,,,,,synthetic-buy,trading212-v2\n";
    const auto parsed =
        NormalizedCsvParser{Broker::Trading212}.parse(header + version2, "adapter.csv", 0);
    EXPECT_TRUE(parsed.mStatement.mTradeInstruments.empty());
    ASSERT_FALSE(parsed.mDiagnostics.empty());
    EXPECT_EQ(parsed.mDiagnostics[0].mSeverity, DiagnosticSeverity::Error);
}
