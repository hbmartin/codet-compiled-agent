#pragma once
#include "codet/core.hpp"
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace codet::detail {
struct DirectorySyncOps {
  int (*set_cloexec)(int) = [](int fd) { return ::fcntl(fd, F_SETFD, FD_CLOEXEC); };
  int (*stat_fd)(int, struct stat *) = ::fstat;
  int (*sync_fd)(int) = ::fsync;
};
void sync_directory(const fs::path &path, const DirectorySyncOps &ops);
} // namespace codet::detail
