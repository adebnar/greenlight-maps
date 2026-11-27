project(traffic_tool)

omim_add_library(traffic_tool_lib
  jam_spec.cpp
  jam_spec.hpp
)

target_link_libraries(traffic_tool_lib
  PUBLIC
    traffic
    geometry
)

omim_add_executable(${PROJECT_NAME} traffic_tool.cpp)

target_link_libraries(${PROJECT_NAME}
  PRIVATE
    traffic_tool_lib
    indexer
    platform
    coding
    gflags::gflags
)

omim_add_test_subdirectory(traffic_tool_tests)
