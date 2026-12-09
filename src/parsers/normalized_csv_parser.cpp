#include "parsers/normalized_csv_parser.hpp"
#include "parsers/traderepublic_parser.hpp"
#include "utils/csv_text_reader.hpp"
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
            valid = valid && row.mFields.at(table.columnIndex("adapter_broker")) == expected;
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
    for (auto& instrument : result.mStatement.mTradeInstruments)
    {
        for (auto& event : instrument.mTransactions)
            rebindEvent(event, mBroker);
        for (auto& event : instrument.mCorporateActions)
            rebindEvent(event, mBroker);
    }
    for (auto& instrument : result.mStatement.mDividendInstruments)
        for (auto& event : instrument.mTransactions)
            rebindEvent(event, mBroker);
    for (auto& instrument : result.mStatement.mInterestInstruments)
        for (auto& event : instrument.mTransactions)
            rebindEvent(event, mBroker);
    for (auto& event : result.mStatement.mBenefitEvents)
        rebindEvent(event, mBroker);
    for (auto& event : result.mStatement.mBondRedemptions)
        rebindEvent(event, mBroker);
    for (auto& event : result.mStatement.mPrivateMarketEvents)
        rebindEvent(event, mBroker);
    for (auto& event : result.mStatement.mIncomePaymentRows)
        rebindEvent(event, mBroker);
    for (auto& event : result.mStatement.mLeftOutRows)
        rebindEvent(event, mBroker);
    return result;
}
} // namespace taxbroker
