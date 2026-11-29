#include "platform/localization.hpp"

#include "platform/settings.hpp"

#include <string>

namespace platform
{
namespace
{
enum class MeasurementType
{
  Distance,
  Speed,
  Altitude
};

LocalizedUnits const & GetLocalizedUnits(measurement_utils::Units units, MeasurementType measurementType)
{
  static LocalizedUnits const lengthImperial = {GetLocalizedString("ft"), GetLocalizedString("mi")};
  static LocalizedUnits const lengthMetric = {GetLocalizedString("m"), GetLocalizedString("km")};

  static LocalizedUnits const speedImperial = {GetLocalizedString("ft"), GetLocalizedString("miles_per_hour")};
  static LocalizedUnits const speedMetric = {GetLocalizedString("m"), GetLocalizedString("kilometers_per_hour")};

  switch (measurementType)
  {
  case MeasurementType::Distance:
  case MeasurementType::Altitude:
    switch (units)
    {
    case measurement_utils::Units::Imperial: return lengthImperial;
    case measurement_utils::Units::Metric: return lengthMetric;
    }
    break;
  case MeasurementType::Speed:
    switch (units)
    {
    case measurement_utils::Units::Imperial: return speedImperial;
    case measurement_utils::Units::Metric: return speedMetric;
    }
  }
  UNREACHABLE();
}
}  // namespace

LocalizedUnits const & GetLocalizedDistanceUnits()
{
  return GetLocalizedUnits(measurement_utils::GetMeasurementUnits(), MeasurementType::Distance);
}

LocalizedUnits const & GetLocalizedAltitudeUnits()
{
  return GetLocalizedUnits(measurement_utils::GetMeasurementUnits(), MeasurementType::Altitude);
}

std::string const & GetLocalizedSpeedUnits(measurement_utils::Units units)
{
  return GetLocalizedUnits(units, MeasurementType::Speed).m_high;
}

std::string const & GetLocalizedSpeedUnits()
{
  return GetLocalizedSpeedUnits(measurement_utils::GetMeasurementUnits());
}

std::string FormatPlaceholders(std::string_view format, std::initializer_list<std::string_view> args)
{
  std::string out;
  out.reserve(format.size() + 32);
  for (size_t i = 0; i < format.size(); ++i)
  {
    if (format[i] != '%' || i + 1 == format.size())
    {
      out += format[i];
      continue;
    }

    char const next = format[i + 1];
    if (next == '%')
    {
      out += '%';
      ++i;
      continue;
    }
    if (next < '1' || next > '9')
    {
      out += '%';
      continue;
    }

    size_t const index = static_cast<size_t>(next - '1');
    size_t end = i + 2;
    if (end + 1 < format.size() && format[end] == '$' &&
        (format[end + 1] == 's' || format[end + 1] == '@' || format[end + 1] == 'd'))
    {
      end += 2;
    }

    if (index < args.size())
      out += *(args.begin() + index);
    else
      out.append(format.substr(i, end - i));
    i = end - 1;
  }
  return out;
}
}  // namespace platform
