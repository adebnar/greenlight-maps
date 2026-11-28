project(traffic_tests)

set(SRC
  crowd_report_sender_test.cpp
  crowd_report_test.cpp
  stretch_tracker_test.cpp
  traffic_info_test.cpp
)

omim_add_test(${PROJECT_NAME} ${SRC} REQUIRE_QT)

target_link_libraries(${PROJECT_NAME} PRIVATE traffic)
