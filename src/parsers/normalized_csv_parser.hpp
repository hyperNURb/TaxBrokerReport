#pragma once
#include "parsers/csv_parser.hpp"

namespace taxbroker {
// Local adapter interchange, not a native broker export. The sidecar manifest maps each
// normalized record back to original file hash and row. No inference of broker identity.
class NormalizedCsvParser final : public CsvParser {
  public:
    explicit NormalizedCsvParser(Broker aBroker) : mBroker{aBroker} {}
    ParseResult
    parse(std::string_view aCsvText, std::string_view aFilename, std::size_t aSourceIndex) override;

  protected:
    Broker broker() const noexcept override {
        return mBroker;
    }

  private:
    Broker mBroker;
};
} // namespace taxbroker
