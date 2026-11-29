project(traffic)

set(SRC
  incidents.cpp
  incidents.hpp
  region_file.cpp
  region_file.hpp
  speed_groups.cpp
  speed_groups.hpp
  traffic_cache.cpp
  traffic_cache.hpp
  traffic_info.cpp
  traffic_info.hpp
  traffic_roads.cpp
  traffic_roads.hpp
  traffic_server_url.cpp
  traffic_server_url.hpp
)

# The crowd reports: without the switch no report, sender or tracker code is built.
if (TRAFFIC_CROWD_REPORTS)
  append(SRC
    crowd_report.cpp
    crowd_report.hpp
    crowd_report_sender.cpp
    crowd_report_sender.hpp
    stretch_tracker.cpp
    stretch_tracker.hpp
  )
endif()

omim_add_library(${PROJECT_NAME} ${SRC})

target_link_libraries(${PROJECT_NAME}
  PUBLIC
    routing_common
    indexer
)

omim_add_test_subdirectory(traffic_tests)
