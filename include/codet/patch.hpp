#pragma once
#include "codet/core.hpp"
namespace codet {
struct IncompletePatchRollback : Error {
  std::exception_ptr cause;
  std::exception_ptr fatal_failure;
  IncompletePatchRollback(std::string message, int code, std::exception_ptr primary,
                          std::exception_ptr failure,
                          std::shared_ptr<const std::string> fallback = {})
      : Error(std::move(message), code), cause(std::move(primary)),
        fatal_failure(std::move(failure)), fallback_report_(std::move(fallback)) {}
  const char *what() const noexcept override {
    return fallback_report_ ? fallback_report_->c_str() : Error::what();
  }

private:
  std::shared_ptr<const std::string> fallback_report_;
};
// Accumulate only failures that should propagate after journaling. Preserve the first on ties.
std::exception_ptr stronger_patch_failure(const std::exception_ptr &first,
                                          const std::exception_ptr &second) noexcept;
// An empty source denotes a create; an empty destination denotes a delete.
// A distinct source and destination form one move throughout publication and rollback.
struct PatchChange {
  fs::path source, destination;
  std::string before_hash, after;
};
struct PatchFileOps {
  virtual ~PatchFileOps() = default;
  virtual void link_exclusive(const fs::path &from, const fs::path &to) const;
  virtual void retire(const fs::path &from, const fs::path &private_name) const;
  virtual void sync_directory(const fs::path &) const;
  // Empty means no ACL. Read failures retain their errno in a std::system_error.
  virtual std::string read_acl(int fd, const fs::path &path) const;
#ifdef __linux__
  virtual std::optional<std::string> read_selinux_label(int fd, const fs::path &path) const;
#endif
  virtual void preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged,
                                 int staged_fd, const Cancellation &) const;
};
void publish_native_patch(const std::vector<PatchChange> &, const Cancellation &,
                          const PatchFileOps &);
std::vector<std::string> patch_lines(const std::string &);
// Consume update chunks from the Codex envelope, matching against the original file.
std::string patch_update(const std::string &, const std::vector<std::string> &, size_t &,
                         const Cancellation &);
} // namespace codet
