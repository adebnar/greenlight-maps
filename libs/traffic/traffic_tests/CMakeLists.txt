project(traffic_tests)

set(SRC
  incidents_test.cpp
  region_file_request_test.cpp
  traffic_info_test.cpp
  traffic_roads_test.cpp
  traffic_server_url_test.cpp
)

if (TRAFFIC_CROWD_REPORTS)
  append(SRC
    crowd_report_sender_test.cpp
    crowd_report_test.cpp
    stretch_tracker_test.cpp
  )
endif()

omim_add_test(${PROJECT_NAME} ${SRC} REQUIRE_QT)

target_link_libraries(${PROJECT_NAME} PRIVATE traffic)
