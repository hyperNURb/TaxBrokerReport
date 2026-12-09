#include "parsers/normalized_csv_parser.hpp"
#include "parsers/traderepublic_parser.hpp"
#include "utils/csv_text_reader.hpp"
#include "taxbroker/currency.hpp"
#include <algorithm>
#include <array>
#include <stdexcept>

namespace taxbroker {
namespace {
void rebind(SourceReference& source, Broker broker) {
    source.mBroker = broker;
}
void rebind(EventMetadata& metadata, Broker broker) {
    for (auto& source : metadata.mSources)
        rebind(source, broker);
}
template <class Event> void rebindEvent(Event& event, Broker broker) {
    rebind(event.mMetadata, broker);
    if constexpr (requires { event.mUnitEvidence; })
        for (auto& evidence : event.mUnitEvidence)
            rebind(evidence.mSource, broker);
    if constexpr (requires { event.mInstrumentEvidence; })
        for (auto& evidence : event.mInstrumentEvidence)
            rebind(evidence.mSource, broker);
    if constexpr (requires { event.mPayerList; })
        if (event.mPayerList)
            event.mPayerList = broker == Broker::Trading212 ? "T212" : "REVOLUT";
}
} // namespace
ParseResult NormalizedCsvParser::parse(std::string_view text,
                                       std::string_view filename,
                                       std::size_t sourceIndex) {
    if (mBroker != Broker::Trading212 && mBroker != Broker::Revolut)
        throw std::invalid_argument("Normalized adapter needs an explicit supported broker");
    const auto table = readCsvText(text, ',', std::array<std::string_view, 1>{"adapter_broker"});
    const std::string_view expected =
        mBroker == Broker::Trading212 ? "trading212-v1" : "revolut-v1";
    bool valid = !table.mFault && !table.mRows.empty();
    if (valid)
        for (const auto& row : table.mRows)
        {
            const auto& marker = row.mFields.at(table.columnIndex("adapter_broker"));
            const std::string version2 =
                mBroker == Broker::Trading212 ? "trading212-v2" : "revolut-v2";
            valid = valid && (marker == expected || marker == version2);
            if (marker == version2)
                for (const auto name :
                     {"adapter_scope", "adapter_tax_currency", "adapter_date_policy"})
                    valid = valid && std::find(table.mHeader.begin(), table.mHeader.end(), name) !=
                                         table.mHeader.end();
        }
    if (valid && std::find(table.mHeader.begin(), table.mHeader.end(), "adapter_tax_currency") !=
                     table.mHeader.end())
        for (const auto& row : table.mRows)
        {
            const auto& code = row.mFields.at(table.columnIndex("adapter_tax_currency"));
            if (!code.empty() && parseCurrencyCode(code) == Currency::Unknown)
                valid = false;
        }
    if (!valid)
    {
        ParseResult result{.mBroker = mBroker};
        auto message = makeDiagnosticMessage(MessageKey::ParseErrorUnreadableFile);
        result.mDiagnostics.push_back(
            {.mSeverity = DiagnosticSeverity::Error,
             .mCode = DiagnosticCode::ParseError,
             .mSourceFile =
                 SourceFilename::tryFromPath(filename).value_or(SourceFilename{}).value(),
             .mMessage = "Invalid local adapter CSV; use scripts/local_finance/prepare.py and "
                         "retain the audit manifest.",
             .mMessageKey = message.mKey,
             .mMessageParams = std::move(message.mParams)});
        return result;
    }
    // Reuse the mature fixed-point CSV/event reader. Its input column grammar is the
    // interchange format only; every source and broker payer namespace is rebound below.
    auto result = tr::TradeRepublicParser{}.parse(text, filename, sourceIndex);
    result.mBroker = mBroker;
    auto column = [&](std::size_t row, std::string_view name) -> std::string_view {
        if (row < 2 || row - 2 >= table.mRows.size())
            return {};
        auto found = std::find(table.mHeader.begin(), table.mHeader.end(), name);
        if (found == table.mHeader.end())
            return {};
        return table.mRows.at(row - 2).mFields.at(
            static_cast<std::size_t>(found - table.mHeader.begin()));
    };
    // A known unconverted event blocks the relevant forms, not unrelated historical years.
    // Unknown scopes retain the broad default; no invalid event is silently dropped.
    for (auto& diagnostic : result.mDiagnostics)
    {
        if (!diagnostic.mRowIndex || diagnostic.mCode != DiagnosticCode::UnknownRowType ||
            column(*diagnostic.mRowIndex, "type") != "ADAPTER_REVIEW_REQUIRED")
            continue;
        const auto scope = column(*diagnostic.mRowIndex, "adapter_scope");
        if (scope == "income" || scope == "income_correction")
            diagnostic.mRowKind = ParsedRowKind::IncomeTax;
        else if (scope == "capital")
            diagnostic.mRowKind = ParsedRowKind::Trade;
        // Management fees remain visible as warnings, never added to a tax deduction.
        else if (scope == "info")
        {
            diagnostic.mSeverity = DiagnosticSeverity::Warning;
            diagnostic.mRowKind = ParsedRowKind::InformationOnly;
        }
    }
    auto restoreMetadata = [&](auto& event) {
        rebindEvent(event, mBroker);
        const auto row = primarySource(event.mMetadata).mSourceRow;
        if (column(row, "adapter_date_policy") == "Europe/Ljubljana")
            event.mMetadata.mOrderingTimestamp.reset(); // ordering remains the actual UTC instant
        if constexpr (requires { event.mTaxCurrency; })
        {
            const auto code = column(row, "adapter_tax_currency");
            if (!code.empty())
            {
                const auto currency = parseCurrencyCode(code);
                event.mTaxCurrency = currency;
            }
        }
    };
    for (auto& instrument : result.mStatement.mTradeInstruments)
    {
        for (auto& event : instrument.mTransactions)
            restoreMetadata(event);
        for (auto& event : instrument.mCorporateActions)
            restoreMetadata(event);
    }
    for (auto& instrument : result.mStatement.mDividendInstruments)
        for (auto& event : instrument.mTransactions)
            restoreMetadata(event);
    for (auto& instrument : result.mStatement.mInterestInstruments)
        for (auto& event : instrument.mTransactions)
            restoreMetadata(event);
    for (auto& event : result.mStatement.mBenefitEvents)
        restoreMetadata(event);
    for (auto& event : result.mStatement.mBondRedemptions)
        restoreMetadata(event);
    for (auto& event : result.mStatement.mPrivateMarketEvents)
        restoreMetadata(event);
    for (auto& event : result.mStatement.mIncomePaymentRows)
        restoreMetadata(event);
    for (auto& event : result.mStatement.mLeftOutRows)
        restoreMetadata(event);
    return result;
}
} // namespace taxbroker
