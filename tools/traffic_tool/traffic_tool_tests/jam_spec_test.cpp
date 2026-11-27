#include "testing/testing.hpp"

#include "traffic_tool/jam_spec.hpp"

#include "traffic/speed_groups.hpp"
#include "traffic/traffic_info.hpp"

#include <vector>

namespace jam_spec_test
{
using namespace traffic_tool;
using traffic::Provenance;
using traffic::SpeedGroup;

UNIT_TEST(JamSpec_Parse)
{
  auto const j = ParseJamSpec("44.9778,-93.2650,300,G1,crowd");
  TEST(j, ());
  TEST_ALMOST_EQUAL_ABS(j->m_center.m_lat, 44.9778, 1e-9, ());
  TEST_ALMOST_EQUAL_ABS(j->m_center.m_lon, -93.2650, 1e-9, ());
  TEST_EQUAL(j->m_radiusM, 300.0, ());
  TEST_EQUAL(j->m_value.m_group, SpeedGroup::G1, ());
  TEST_EQUAL(j->m_value.m_provenance, Provenance::Crowd, ());

  auto const closure = ParseJamSpec("44.9778,-93.2650,300,TempBlock");
  TEST(closure, ());
  TEST_EQUAL(closure->m_value.m_group, SpeedGroup::TempBlock, ());
  TEST_EQUAL(closure->m_value.m_provenance, Provenance::Official, ());
}

UNIT_TEST(JamSpec_ParseRejectsBadInput)
{
  for (auto const * bad :
       {"", "44.9,-93.2,300", "44.9,-93.2,300,G9", "95,-93.2,300,G1", "44.9,-193.2,300,G1", "44.9,-93.2,-5,G1",
        "44.9,-93.2,0,G1", "44.9,-93.2,300,Unknown", "a,b,c,G1", "44.9x,-93.2,300,G1", "44.9,-93.2,300,G1,official",
        "44.9,-93.2,300,G1,crowd,extra", "nan,-93.2,300,G1", "44.9,-93.2,inf,G1", " 44.9,-93.2,300,G1"})
    TEST(!ParseJamSpec(bad), (bad));
}

UNIT_TEST(BuildValues_LaterJamWins)
{
  using Id = traffic::TrafficInfo::RoadSegmentId;
  std::vector<Id> const keys = {Id(1, 0, 0), Id(1, 1, 0), Id(2, 0, 0)};
  JamSpec const a{{0, 0}, 100, {SpeedGroup::G1, Provenance::Official}};
  JamSpec const b{{1, 1}, 100, {SpeedGroup::TempBlock, Provenance::Crowd}};
  std::vector<JamSpec> const jams = {a, b};
  auto const inside = [&](Id const & id, JamSpec const & j)
  {
    bool const isA = j.m_value.m_group == SpeedGroup::G1;
    return isA ? id.GetFid() == 1 : (id.GetFid() == 1 && id.GetIdx() == 1);
  };
  auto const v = BuildValues(keys, inside, jams);
  TEST_EQUAL(v.size(), 3, ());
  TEST_EQUAL(v[0], (traffic::TrafficValue{SpeedGroup::G1, Provenance::Official}), ());
  TEST_EQUAL(v[1], (traffic::TrafficValue{SpeedGroup::TempBlock, Provenance::Crowd}), ());
  TEST_EQUAL(v[2], (traffic::TrafficValue{SpeedGroup::Unknown, Provenance::Official}), ());
}

UNIT_TEST(BuildValues_NoJamsAllUnknown)
{
  using Id = traffic::TrafficInfo::RoadSegmentId;
  std::vector<Id> const keys = {Id(1, 0, 0), Id(1, 0, 1)};
  auto const v = BuildValues(keys, [](Id const &, JamSpec const &) { return true; }, {});
  TEST_EQUAL(v, std::vector<traffic::TrafficValue>(2), ());
}
}  // namespace jam_spec_test
