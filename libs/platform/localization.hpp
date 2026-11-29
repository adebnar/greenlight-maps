#pragma once

#include <initializer_list>
#include <memory>
#include <string>
#include <string_view>

#include "platform/measurement_utils.hpp"

namespace platform
{
class StringCollator
{
public:
  virtual ~StringCollator() = default;
  virtual bool Less(std::string const & lhs, std::string const & rhs) const = 0;
};

std::unique_ptr<StringCollator> CreateStringCollator(std::string const & locale);

struct LocalizedUnits
{
  std::string m_low;
  std::string m_high;
};

extern std::string GetLocalizedTypeName(std::string const & type);
extern std::string GetLocalizedBrandName(std::string const & brand);
extern std::string GetLocalizedString(std::string const & key);
extern std::string GetCurrencySymbol(std::string const & currencyCode);
extern std::string GetLocalizedMyPositionBookmarkName();

extern LocalizedUnits const & GetLocalizedDistanceUnits();
extern LocalizedUnits const & GetLocalizedAltitudeUnits();

extern std::string const & GetLocalizedSpeedUnits(measurement_utils::Units units);
extern std::string const & GetLocalizedSpeedUnits();

// Puts |args| into the numbered placeholders of a string of GetLocalizedString() in the form each platform's
// file has it: %1$s (Android), %1 (Qt), %1$@ (Apple), %1$d. Everything else is copied, the args too.
std::string FormatPlaceholders(std::string_view format, std::initializer_list<std::string_view> args);
}  // namespace platform
