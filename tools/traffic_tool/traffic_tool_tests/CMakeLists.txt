project(traffic_tool_tests)

set(SRC jam_spec_test.cpp)

omim_add_test(${PROJECT_NAME} ${SRC})

target_link_libraries(${PROJECT_NAME} PRIVATE traffic_tool_lib)
