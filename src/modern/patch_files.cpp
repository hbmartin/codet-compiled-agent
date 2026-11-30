#include "codet/patch.hpp"
#include "codet/process_control.hpp"
#include "codet/support.hpp"
#include <algorithm>
#include <array>
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <string_view>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>
#ifdef __APPLE__
#include <copyfile.h>
#include <openssl/evp.h>
#include <sys/acl.h>
#endif
#if defined(__APPLE__) || defined(__linux__)
#include <sys/xattr.h>
#endif

namespace codet {
namespace {
[[noreturn]] void io_error(const char *operation, const fs::path &path) {
  const int error = errno;
  throw Error(std::string(operation) + " " + path.string() + ": " + std::strerror(error));
}

struct Descriptor {
  int fd;
  explicit Descriptor(int value) : fd(value) {}
  ~Descriptor() {
    if (fd >= 0)
      ::close(fd);
  }
  Descriptor(const Descriptor &) = delete;
  Descriptor &operator=(const Descriptor &) = delete;
};

void write_bytes(int fd, const char *data, size_t size, const fs::path &path) {
  while (size) {
    const auto n = ::write(fd, data, std::min<size_t>(size, 65536));
    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0)
      io_error("Write patch stage", path);
    data += n;
    size -= static_cast<size_t>(n);
  }
}

struct stat inspect(const fs::path &path) {
  struct stat status {};
  if (::lstat(path.c_str(), &status) != 0)
    io_error("Inspect patch file", path);
  if (!S_ISREG(status.st_mode))
    throw Error("Patch requires a regular file: " + path.string());
  return status;
}

bool same_identity(const struct stat &a, const struct stat &b) {
  return a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

enum class MetadataRead : std::uint8_t { strict, deletion, published };
struct PatchMetadata {
  // The empty key denotes the ACL. A present key with no value is known by
  // name, but its value could not be read under the Delete policy.
  std::map<std::string, std::optional<std::string>> values;
  bool listed = true;

  bool matches(const PatchMetadata &observed) const {
    if (listed && (!observed.listed || values.size() != observed.values.size()))
      return false;
    for (const auto &entry : values) {
      const auto it = observed.values.find(entry.first);
      if (it == observed.values.end() || (entry.second && entry.second != it->second))
        return false;
    }
    return true;
  }
};
PatchMetadata read_metadata(const PatchFileOps &, const fs::path &, const Cancellation &,
                            MetadataRead, const PatchMetadata *expected = nullptr);

bool same_version(const struct stat &a, const struct stat &b, bool check_ctime = true) {
#ifdef __APPLE__
  if (a.st_flags != b.st_flags)
    return false;
  const auto modified_a = a.st_mtimespec, modified_b = b.st_mtimespec;
  const auto changed_a = a.st_ctimespec, changed_b = b.st_ctimespec;
#else
  const auto modified_a = a.st_mtim, modified_b = b.st_mtim;
  const auto changed_a = a.st_ctim, changed_b = b.st_ctim;
#endif
  return same_identity(a, b) && a.st_size == b.st_size && a.st_mode == b.st_mode &&
         a.st_uid == b.st_uid && a.st_gid == b.st_gid && modified_a.tv_sec == modified_b.tv_sec &&
         modified_a.tv_nsec == modified_b.tv_nsec &&
         (!check_ctime ||
          (changed_a.tv_sec == changed_b.tv_sec && changed_a.tv_nsec == changed_b.tv_nsec));
}

enum class VersionCheck : std::uint8_t { unchanged, namespace_change, rollback_destination };

struct FileVersion {
  struct stat status {};
  std::string hash;
  PatchMetadata metadata;
  const PatchFileOps &ops;
  MetadataRead source_policy = MetadataRead::strict;

  explicit FileVersion(const PatchFileOps &operations) : ops(operations) {}

  // link and rename may advance ctime. Only accept the new timestamp once the
  // identity, other stat fields, contents and independent metadata still match.
  struct stat verify(const fs::path &path, const Cancellation &cancel, VersionCheck check,
                     MetadataRead policy) const {
    // A writer may attach an application attribute during the post-link check.
    // Restart that observation only across a ctime-only change at this boundary.
    for (int attempt = 0; attempt < 3; ++attempt) {
      const auto observed = inspect(path);
      if (!same_version(status, observed, check != VersionCheck::namespace_change) ||
          digest(NativeFileSystem{}.read(path)) != hash)
        break;
      bool complete = true;
      if (check != VersionCheck::unchanged) {
        try {
          if (!metadata.matches(read_metadata(ops, path, cancel, policy, &metadata)))
            break;
        } catch (const std::system_error &error) {
          if (policy != MetadataRead::published || error.code() != std::errc::result_out_of_range)
            throw Error(error.what());
          // flistxattr/getxattr can report ERANGE if a writer changed the list
          // or value between sizing and reading it.
          complete = false;
        }
      }
      const auto final = inspect(path);
      if (complete && same_version(observed, final))
        return final;
      if (policy != MetadataRead::published || !same_version(observed, final, false))
        break;
    }
    throw Error("File changed during patch: " + path.string());
  }
  void verify(const fs::path &path, const Cancellation &cancel) const {
    (void)verify(path, cancel, VersionCheck::unchanged, source_policy);
  }
  void record_namespace_change(const fs::path &path, const Cancellation &cancel) {
    status = verify(path, cancel, VersionCheck::namespace_change, source_policy);
  }
  void record_publication(const fs::path &path, bool allow_annotations) {
    status = verify(path, Cancellation{}, VersionCheck::namespace_change,
                    allow_annotations ? MetadataRead::published : MetadataRead::strict);
  }
};

using SourceVersions = std::map<std::pair<dev_t, ino_t>, FileVersion>;

enum class FailurePriority { ordinary, interruption, resource, allocation };

FailurePriority patch_failure_priority(const std::exception_ptr &failure) noexcept {
  if (!failure)
    return FailurePriority::ordinary;
  try {
    std::rethrow_exception(failure);
  } catch (const std::bad_alloc &) {
    return FailurePriority::allocation;
  } catch (const ProcessResourceError &) {
    return FailurePriority::resource;
  } catch (const Error &error) {
    return error.code == 130 ? FailurePriority::interruption : FailurePriority::ordinary;
  } catch (const std::exception &) {
    return FailurePriority::ordinary;
  } catch (...) {
    return FailurePriority::resource;
  }
}

template <class Describe>
void describe_failure(const std::exception_ptr &failure, Describe describe) {
  try {
    std::rethrow_exception(failure);
  } catch (const std::exception &error) {
    describe(error.what());
  } catch (...) {
    describe("Unknown patch failure");
  }
}

int patch_failure_code(const std::exception_ptr &primary,
                       const std::exception_ptr &fatal) noexcept {
  const auto priority = patch_failure_priority(fatal);
  if (priority == FailurePriority::interruption)
    return 130;
  if (priority != FailurePriority::ordinary)
    return 1;
  try {
    std::rethrow_exception(primary);
  } catch (const Error &error) {
    return error.code;
  } catch (...) {
    return 1;
  }
}

struct RecoveryEntry {
  std::string location, before_image;
  std::string_view operation;
  std::exception_ptr failure;
};

constexpr std::string_view restore_link = "Could not link captured file at ";
constexpr std::string_view restore_verify = "Could not verify restored link at ";
constexpr std::string_view restore_sync = "Could not sync directory after restoring link at ";
constexpr size_t max_restore_label =
    std::max({restore_link.size(), restore_verify.size(), restore_sync.size()});

class Stage {
  fs::path directory_;
  bool keep_ = false;

public:
  fs::path file, retired;
  RecoveryEntry restoration;
  explicit Stage(const fs::path &parent) {
    auto pattern = (parent / ".codet-patch-XXXXXX").string();
    if (!::mkdtemp(pattern.data()))
      io_error("Create private patch stage in", parent);
    directory_ = pattern;
    file = directory_ / "data";
    retired = directory_ / "retired";
  }
  ~Stage() {
    if (!keep_) {
      (void)::unlink(retired.c_str());
      (void)::unlink(file.c_str());
      (void)::rmdir(directory_.c_str());
    }
  }
  Stage(const Stage &) = delete;
  Stage &operator=(const Stage &) = delete;
  void keep() noexcept {
    keep_ = true;
  }
  void restore_retired(const fs::path &path, const PatchFileOps &ops,
                       const std::exception_ptr &primary, FileVersion *known = nullptr) {
    auto context = restore_link;
    try {
      ops.link_exclusive(retired, path);
      if (known) {
        context = restore_verify;
        known->record_namespace_change(path, Cancellation{});
      }
      context = restore_sync;
      ops.sync_directory(path.parent_path());
    } catch (...) {
      keep();
      restoration.operation = context;
      restoration.failure = std::current_exception();
      std::rethrow_exception(primary);
    }
  }
};

// POSIX has no conditional unlink. Move the public name into a private directory, then
// verify what actually moved before permitting cleanup. If another writer won the race,
// restore that exact inode without overwriting a new occupant.
void retire_verified(const fs::path &path, Stage &stage, FileVersion &expected,
                     const PatchFileOps &ops, const Cancellation &cancel) {
  // A directory cannot replace a regular file by rename. With an empty slot
  // the rename could instead take an entire competing directory off its public path.
  const int placeholder = ::open(stage.retired.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (placeholder < 0)
    io_error("Reserve patch retirement slot", stage.retired);
  if (::close(placeholder) != 0)
    io_error("Close patch retirement slot", stage.retired);
  ops.retire(path, stage.retired);
  try {
    expected.record_namespace_change(stage.retired, cancel);
  } catch (const Error &error) {
    stage.restore_retired(path, ops, std::current_exception(),
                          error.code == 130 ? &expected : nullptr);
    throw Error("Cannot retire " + path.string() + ": " + error.what(), error.code);
  } catch (...) {
    stage.restore_retired(path, ops, std::current_exception());
    throw;
  }
}

// The checked pathname can change before rename. Capture its occupant in private storage,
// then claim the public name exclusively. Apply the same ordering when undoing an Update.
void replace_verified(const fs::path &path, Stage &displaced, FileVersion &expected,
                      const fs::path &replacement, const PatchFileOps &ops,
                      const Cancellation &cancel) {
  retire_verified(path, displaced, expected, ops, cancel);
  try {
    ops.link_exclusive(replacement, path);
  } catch (...) {
    displaced.restore_retired(path, ops, std::current_exception(), &expected);
    throw;
  }
}

class CreatedParents {
  struct Entry {
    fs::path path;
    struct stat identity {};
    bool created = false;
  };
  std::vector<Entry> entries_;
  bool committed_ = false;

public:
  void create(const fs::path &path) {
    auto &entry = entries_.emplace_back(Entry{path});
    if (fs::create_directory(path) && ::lstat(path.c_str(), &entry.identity) == 0 &&
        S_ISDIR(entry.identity.st_mode))
      entry.created = true;
  }
  void commit() noexcept {
    committed_ = true;
  }
  ~CreatedParents() {
    if (committed_)
      return;
    for (auto it = entries_.rbegin(); it != entries_.rend(); ++it) {
      struct stat current {};
      if (it->created && ::lstat(it->path.c_str(), &current) == 0 && S_ISDIR(current.st_mode) &&
          same_identity(it->identity, current))
        (void)::rmdir(it->path.c_str());
    }
  }
};

void create_parents(const fs::path &parent, const PatchFileOps &ops, CreatedParents &created) {
  std::vector<fs::path> missing;
  for (auto path = parent; !fs::exists(path); path = path.parent_path()) {
    if (path.empty() || path == path.root_path())
      throw Error("Missing patch destination root");
    missing.push_back(path);
  }
  for (auto it = missing.rbegin(); it != missing.rend(); ++it) {
    created.create(*it);
    ops.sync_directory(it->parent_path());
  }
}

#if defined(__APPLE__) || defined(__linux__)
[[noreturn]] void metadata_error(const std::string &message, const fs::path &path, int reason) {
  throw std::system_error(reason, std::generic_category(),
                          std::string(message) + " " + path.string());
}

ssize_t list_attributes(int fd, char *buffer, size_t size) {
#ifdef __APPLE__
  return ::flistxattr(fd, buffer, size, 0);
#else
  return ::flistxattr(fd, buffer, size);
#endif
}
ssize_t get_attribute(int fd, const char *name, void *buffer, size_t size) {
#ifdef __APPLE__
  return ::fgetxattr(fd, name, buffer, size, 0, 0);
#else
  return ::fgetxattr(fd, name, buffer, size);
#endif
}

size_t attr_size(int fd, const std::string &name, const fs::path &path) {
  const auto n = get_attribute(fd, name.c_str(), nullptr, 0);
  const int failure = errno;
  if (n < 0)
    metadata_error("Read patch attribute " + name + " in", path, failure);
  return static_cast<size_t>(n);
}
std::set<std::string> attr_names(int fd, const fs::path &path) {
  const auto n = list_attributes(fd, nullptr, 0);
  const int size_error = errno;
#ifdef __linux__
  if (n < 0 && size_error == EOPNOTSUPP)
    return {};
#endif
  if (n < 0)
    metadata_error("Enumerate patch attributes in", path, size_error);
  if (n > ssize_t{1024} * 1024)
    metadata_error("Attribute list too large to verify:", path, E2BIG);
  if (!n)
    return {};
  std::string names(static_cast<size_t>(n), '\0');
  const auto got = list_attributes(fd, names.data(), names.size());
  const int read_error = errno;
  if (got != n)
    metadata_error("Cannot verify attribute list:", path, got < 0 ? read_error : ERANGE);
  std::set<std::string> result;
  for (size_t i = 0; i < names.size();) {
    const auto end = names.find('\0', i);
    if (end == std::string::npos || end == i)
      throw Error("Invalid attribute list: " + path.string());
    result.emplace(names.substr(i, end - i));
    i = end + 1;
  }
  return result;
}
std::string attribute(int fd, const std::string &name, const fs::path &path) {
  const auto n = attr_size(fd, name, path);
  if (n > size_t{1024} * 1024)
    metadata_error("Attribute " + name + " too large to preserve in", path, E2BIG);
  std::string value(n, '\0');
  const auto got = get_attribute(fd, name.c_str(), value.data(), n);
  const int failure = errno;
  if (got != static_cast<ssize_t>(n))
    metadata_error("Cannot read attribute " + name + " in", path, got < 0 ? failure : ERANGE);
  return value;
}
#endif
#ifdef __APPLE__
std::string acl_text(int fd, const fs::path &path) {
  const auto acl = ::acl_get_fd(fd);
  const int acl_error = errno;
  if (!acl) {
    if (acl_error == ENOENT)
      return {};
    metadata_error("Read patch ACL on", path, acl_error);
  }
  std::unique_ptr<void, decltype(&::acl_free)> owner(acl, ::acl_free);
  ssize_t size = 0;
  char *text = ::acl_to_text(acl, &size);
  const int text_error = errno;
  if (!text || size < 0)
    metadata_error("Inspect patch ACL on", path, text_error);
  std::unique_ptr<void, decltype(&::acl_free)> text_owner(text, ::acl_free);
  return {text, static_cast<size_t>(size)};
}
// Resource forks can exceed the entire working memory of a target machine.
template <class Consume>
void read_fork(const fs::path &source, const Cancellation &cancel, Consume consume) {
  const auto from = source / "..namedfork/rsrc";
  const int fd = ::open(from.c_str(), O_RDONLY);
  const int open_error = errno;
  Descriptor input(fd);
  if (input.fd < 0)
    metadata_error("Open patch resource fork", from, open_error);
  std::array<char, 32768> data{};
  for (;;) {
    cancel.check();
    const auto n = ::read(input.fd, data.data(), data.size());
    const int read_error = errno;
    if (n < 0 && read_error == EINTR)
      continue;
    if (n < 0)
      metadata_error("Read patch resource fork", from, read_error);
    if (!n)
      return;
    consume(data.data(), static_cast<size_t>(n));
  }
}

void copy_fork(const fs::path &source, const fs::path &target, const Cancellation &cancel) {
  const auto to = target / "..namedfork/rsrc";
  Descriptor output(::open(to.c_str(), O_WRONLY | O_TRUNC | O_CREAT, 0600));
  if (output.fd < 0)
    io_error("Open staged resource fork", to);
  read_fork(source, cancel,
            [&](const char *data, size_t size) { write_bytes(output.fd, data, size, to); });
  if (::fsync(output.fd))
    io_error("Sync staged resource fork", to);
}

std::string fork_digest(const fs::path &source, const Cancellation &cancel) {
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx(EVP_MD_CTX_new(), EVP_MD_CTX_free);
  if (!ctx || EVP_DigestInit_ex(ctx.get(), EVP_sha256(), nullptr) != 1)
    throw Error("Cannot initialize resource fork digest: " + source.string());
  read_fork(source, cancel, [&](const char *data, size_t size) {
    if (EVP_DigestUpdate(ctx.get(), data, size) != 1)
      throw Error("Cannot hash resource fork: " + source.string());
  });
  std::array<unsigned char, EVP_MAX_MD_SIZE> sum{};
  unsigned int length = 0;
  if (EVP_DigestFinal_ex(ctx.get(), sum.data(), &length) != 1)
    throw Error("Cannot finish resource fork digest: " + source.string());
  return {reinterpret_cast<const char *>(sum.data()), length};
}
#elif defined(__linux__)
constexpr char access_acl[] = "system.posix_acl_access";
constexpr char selinux_label[] = "security.selinux";

bool application_attribute(const std::string &name) {
  return name.size() > 5 && name.compare(0, 5, "user.") == 0;
}

void preserve_linux_attributes(const fs::path &source, int source_fd, const fs::path &staged,
                               int staged_fd, const Cancellation &cancel) {
  const auto names = attr_names(source_fd, source);
  const auto inherited = attr_names(staged_fd, staged);
  // The private stage may already carry the read-only mode of a source assigned
  // user attributes before it became read-only. Restore its mode before copying the ACL.
  const bool writes_user_attrs =
      std::any_of(names.begin(), names.end(), application_attribute) ||
      std::any_of(inherited.begin(), inherited.end(), application_attribute);
  struct stat status {};
  if (writes_user_attrs && ::fstat(staged_fd, &status) < 0)
    io_error("Inspect staged attribute permissions on", staged);
  const bool needs_write = writes_user_attrs && !(status.st_mode & S_IWUSR);
  if (needs_write && ::fchmod(staged_fd, (status.st_mode & 0777) | S_IWUSR) < 0)
    io_error("Prepare staged attribute permissions on", staged);
  for (const auto &name : names) {
    cancel.check();
    // ACLs are copied separately. Leave SELinux labels to the kernel. The
    // staged snapshot must match the source, including the presence and value of its label.
    if (name == access_acl || name == selinux_label)
      continue;
    if (!application_attribute(name))
      throw Error("Cannot preserve attribute on edited file: " + source.string() + " (" + name +
                  ")");
    const auto value = attribute(source_fd, name, source);
    if (::fsetxattr(staged_fd, name.c_str(), value.data(), value.size(), 0) < 0) {
      const int error = errno;
      throw std::system_error(error, std::generic_category(),
                              "Cannot copy " + name + " to " + staged.string());
    }
  }
  for (const auto &name : inherited) {
    cancel.check();
    if (name == access_acl || name == selinux_label || names.count(name))
      continue;
    if (!application_attribute(name))
      throw Error("Unexpected protected attribute on staged file: " + staged.string() + " (" +
                  name + ")");
    if (::fremovexattr(staged_fd, name.c_str()) < 0) {
      const int error = errno;
      throw std::system_error(error, std::generic_category(),
                              "Cannot remove inherited " + name + " from " + staged.string());
    }
  }
  if (needs_write && ::fchmod(staged_fd, status.st_mode & 0777) < 0)
    io_error("Restore staged attribute permissions on", staged);
}

std::optional<std::string> linux_attribute(int fd, const fs::path &path, const char *name) {
  const auto size = ::fgetxattr(fd, name, nullptr, 0);
  if (size < 0) {
    if (errno == ENODATA || errno == EOPNOTSUPP)
      return std::nullopt;
    const int error = errno;
    throw std::system_error(error, std::generic_category(),
                            "Cannot inspect " + std::string(name) + " on " + path.string());
  }
  std::string value(static_cast<size_t>(size), '\0');
  const auto got = ::fgetxattr(fd, name, value.data(), value.size());
  if (got != size) {
    const int error = got < 0 ? errno : ERANGE;
    throw std::system_error(error, std::generic_category(),
                            "Cannot read " + std::string(name) + " on " + path.string());
  }
  return value;
}
#endif

template <class Read>
auto metadata_part(MetadataRead policy, Read read) -> std::optional<decltype(read())> {
  try {
    return read();
  } catch (const std::system_error &error) {
    const auto reason = error.code();
    if (policy == MetadataRead::deletion &&
        (reason == std::errc::permission_denied || reason == std::errc::operation_not_permitted ||
         reason == std::errc::argument_list_too_long))
      return std::nullopt;
    if (policy == MetadataRead::published && reason == std::errc::result_out_of_range)
      throw;
    throw Error(error.what());
  }
}

#ifdef __APPLE__
bool application_attribute(const std::string &name) {
  const auto separator = name.find('.');
  if (!separator || separator == std::string::npos || separator + 1 == name.size())
    return false;
  const std::string_view value(name);
  for (const std::string_view reserved : {"com.apple", "system", "security", "trusted"})
    if (value.substr(0, reserved.size()) == reserved &&
        (value.size() == reserved.size() || value[reserved.size()] == '.'))
      return false;
  return true;
}
#endif

PatchMetadata read_metadata(const PatchFileOps &ops, const fs::path &path, int fd,
                            const Cancellation &cancel, MetadataRead policy,
                            const PatchMetadata *expected) {
  cancel.check();
  PatchMetadata result;
  result.values.emplace("", metadata_part(policy, [&] { return ops.read_acl(fd, path); }));
#ifdef __linux__
  // On context mounts the kernel supplies an effective label that flistxattr can omit.
  result.values.emplace(selinux_label, metadata_part(policy, [&] {
                          const auto label = ops.read_selinux_label(fd, path);
                          return label ? digest(*label) : std::string{};
                        }));
#endif
#if defined(__APPLE__) || defined(__linux__)
  auto names = metadata_part(policy, [&] { return attr_names(fd, path); });
  if (!names) {
    result.listed = false;
    return result;
  }
  for (const auto &name : *names) {
    cancel.check();
#ifdef __linux__
    if (name == access_acl || name == selinux_label)
      continue; // These have dedicated snapshot entries.
#endif
    if (policy == MetadataRead::published && expected && !expected->values.count(name) &&
        application_attribute(name))
      continue; // Do not read or adopt an annotating writer's value.
    result.values.emplace(name, metadata_part(policy, [&] {
#ifdef __APPLE__
                            if (name == "com.apple.ResourceFork")
                              return fork_digest(path, cancel);
#endif
                            return digest(attribute(fd, name, path));
                          }));
  }
#else
  (void)expected;
#endif
  return result;
}

PatchMetadata read_metadata(const PatchFileOps &ops, const fs::path &path,
                            const Cancellation &cancel, MetadataRead policy,
                            const PatchMetadata *expected) {
  Descriptor input(::open(path.c_str(), O_RDONLY | O_NONBLOCK | O_NOFOLLOW));
  if (input.fd < 0)
    io_error("Open patch file metadata in", path);
  return read_metadata(ops, path, input.fd, cancel, policy, expected);
}

struct Prepared {
  const PatchChange &change;
  const PatchFileOps &ops;
  std::unique_ptr<Stage> backup, staged;
  FileVersion *original = nullptr;
  FileVersion replacement;
  RecoveryEntry undo;
  bool published = false, publication_verified = false, retired = false, unreadable_add = false;

  Prepared(const PatchChange &c, const PatchFileOps &o) : change(c), ops(o), replacement(o) {}
  void prepare_recovery() {
    undo.location = safe_text(change.source.string() + " -> " + change.destination.string());
    if (backup) {
      undo.before_image = safe_text(" (before-image: " + backup->file.string() + ")");
      backup->restoration.location =
          safe_text(change.source.string() + "; retained at " + backup->retired.string());
    }
    if (staged)
      staged->restoration.location =
          safe_text(change.destination.string() + "; retained at " + staged->retired.string());
  }
  std::array<const RecoveryEntry *, 3> recovery_entries() const noexcept {
    return {backup ? &backup->restoration : nullptr, staged ? &staged->restoration : nullptr,
            &undo};
  }
  void prepare(SourceVersions &sources, CreatedParents &parents, const Cancellation &cancel) {
    const auto &src = change.source, &dst = change.destination;
    if (!src.empty()) {
      const auto status = inspect(src);
      auto [it, inserted] = sources.try_emplace({status.st_dev, status.st_ino}, ops);
      original = &it->second;
      if (inserted) {
        original->status = status;
        original->hash = change.before_hash;
        original->source_policy = dst.empty() ? MetadataRead::deletion : MetadataRead::strict;
        original->metadata = read_metadata(ops, src, cancel, original->source_policy);
      } else if (!dst.empty() && original->source_policy == MetadataRead::deletion) {
        // Another change edits a hard-link alias. That makes complete metadata
        // mandatory for this shared inode before any operation may publish.
        auto complete = read_metadata(ops, src, cancel, MetadataRead::strict);
        if (!original->metadata.matches(complete))
          throw Error("File changed while preparing patch: " + src.string());
        original->metadata = std::move(complete);
        original->source_policy = MetadataRead::strict;
      }
      if (change.before_hash != original->hash)
        throw Error("File changed while preparing patch: " + src.string());
      original->verify(src, cancel);
      if (!dst.empty() && (status.st_mode & 07000))
        throw Error("Cannot preserve special mode bits on an edited file: " + src.string());
#ifdef __APPLE__
      if (!dst.empty() && status.st_flags != 0)
        throw Error("Cannot preserve file flags on an edited file: " + src.string());
#endif
      backup = std::make_unique<Stage>(src.parent_path());
      // Keep the original inode, including the resource fork and ACL, for rollback.
      ops.link_exclusive(src, backup->file);
      original->record_namespace_change(backup->file, cancel);
      original->verify(src, cancel);
      // A private before-image must survive directory writeback before any name is retired.
      ops.sync_directory(backup->file.parent_path());
      ops.sync_directory(src.parent_path());
    }
    if (dst.empty())
      return;
    if (change.after.size() > size_t{16} * 1024 * 1024)
      throw Error("Write exceeds 16 MiB limit");
    create_parents(dst.parent_path(), ops, parents);
    staged = std::make_unique<Stage>(dst.parent_path());
    // The stage directory is private. Let open apply the process umask to a new file.
    Descriptor out(::open(staged->file.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644));
    if (out.fd < 0)
      io_error("Create staged patch file", dst);
#ifdef __APPLE__
    if (backup && ::fchmod(out.fd, 0600))
      io_error("Set private patch stage mode for", dst);
#endif
    write_bytes(out.fd, change.after.data(), change.after.size(), staged->file);
    if (backup) {
      const auto &status = original->status;
      Descriptor input(::open(backup->file.c_str(), O_RDONLY | O_NOFOLLOW));
      if (input.fd < 0)
        io_error("Open patch before-image", src);
      struct stat created {};
#ifndef __APPLE__
      if (::fstat(out.fd, &created) ||
          ((created.st_uid != status.st_uid || created.st_gid != status.st_gid) &&
           ::fchown(out.fd, status.st_uid, status.st_gid)) ||
          ::fchmod(out.fd, status.st_mode & 0777))
        io_error("Preserve patch permissions on", dst);
#endif
      try {
        ops.preserve_metadata(backup->file, input.fd, staged->file, out.fd, cancel);
#ifdef __APPLE__
        if (::fstat(out.fd, &created) ||
            ((created.st_uid != status.st_uid || created.st_gid != status.st_gid) &&
             ::fchown(out.fd, status.st_uid, status.st_gid)) ||
            ::fchmod(out.fd, status.st_mode & 0777))
          io_error("Preserve patch permissions on", dst);
        if (acl_text(out.fd, dst) != acl_text(input.fd, src) &&
            ::fcopyfile(input.fd, out.fd, nullptr, COPYFILE_ACL))
          io_error("Copy patch ACL to", dst);
#endif
      } catch (const std::system_error &error) {
        throw Error("Preserving metadata for " + src.string() + ": " + error.what());
      } catch (const Error &error) {
        if (error.code == 130)
          throw;
        throw Error("Preserving metadata for " + src.string() + ": " + error.what(), error.code);
      }
      if (::fstat(out.fd, &created) || created.st_uid != status.st_uid ||
          created.st_gid != status.st_gid || (created.st_mode & 07777) != (status.st_mode & 07777))
        throw Error("Cannot verify staged patch permissions: " + dst.string());
#ifdef __APPLE__
      if (created.st_flags != status.st_flags)
        throw Error("Cannot verify staged patch flags: " + dst.string());
#endif
    }
    if (::fsync(out.fd))
      io_error("Sync staged patch file", dst);
    replacement.status = inspect(staged->file);
    replacement.hash = digest(change.after);
    if (replacement.status.st_size != static_cast<off_t>(change.after.size()))
      throw Error("Cannot verify staged patch size: " + dst.string());
    if (!original && ::access(staged->file.c_str(), R_OK) != 0) {
      if (errno != EACCES)
        io_error("Inspect staged patch access on", dst);
      // An Add can be write-only from birth. Its exclusive link is safe, but
      // a later rollback cannot prove its contents and metadata are still ours.
      unreadable_add = true;
    } else {
      try {
        replacement.metadata =
            read_metadata(ops, staged->file, out.fd, cancel, MetadataRead::strict, nullptr);
      } catch (const Error &error) {
        if (error.code == 130)
          throw;
        throw Error("Verifying metadata for " + dst.string() + ": " + error.what(), error.code);
      }
      if (original && !original->metadata.matches(replacement.metadata))
        throw Error("Cannot verify staged patch metadata: " + dst.string());
    }
  }

  void commit(const Cancellation &cancel) {
    const auto &src = change.source, &dst = change.destination;
    if (backup)
      original->verify(src, cancel);
    if (staged) {
      if (src == dst)
        replace_verified(dst, *backup, *original, staged->file, ops, cancel);
      else
        ops.link_exclusive(staged->file, dst);
      published = true;
      if (unreadable_add) {
        if (!same_version(replacement.status, inspect(dst), false))
          throw Error("Patch destination changed after publication: " + dst.string());
      } else {
        replacement.record_publication(dst, src.empty() || src == dst);
      }
      publication_verified = true;
      cancel.check();
      ops.sync_directory(dst.parent_path());
    }
    if (backup && src != dst) {
      cancel.check();
      if (published)
        replacement.verify(dst, cancel);
      original->verify(src, cancel);
      retire_verified(src, *backup, *original, ops, cancel);
      retired = true;
      cancel.check();
      ops.sync_directory(src.parent_path());
      if (published)
        replacement.verify(dst, Cancellation{});
    }
  }

  void rollback() {
    const auto &src = change.source, &dst = change.destination;
    const Cancellation undo;
    if (retired) {
      original->verify(backup->file, undo);
      ops.link_exclusive(backup->file, src);
      original->record_namespace_change(src, undo);
      ops.sync_directory(src.parent_path());
    }
    if (published) {
      if (unreadable_add)
        throw Error("Cannot verify unreadable patch addition for rollback: " + dst.string());
      if (!publication_verified)
        replacement.record_namespace_change(dst, undo);
      (void)replacement.verify(dst, undo, VersionCheck::rollback_destination, MetadataRead::strict);
      if (src == dst) {
        original->verify(backup->file, undo);
        replace_verified(dst, *staged, replacement, backup->file, ops, undo);
        original->record_namespace_change(dst, undo);
        ops.sync_directory(dst.parent_path());
        return;
      }
      if (backup)
        original->verify(src, undo);
      retire_verified(dst, *staged, replacement, ops, undo);
      try {
        ops.sync_directory(dst.parent_path());
        if (backup)
          original->verify(src, undo);
      } catch (...) {
        // A competing change can remove the restored source during destination retirement.
        if (backup)
          staged->restore_retired(dst, ops, std::current_exception(), &replacement);
        throw;
      }
    }
  }
};
} // namespace

std::exception_ptr stronger_patch_failure(const std::exception_ptr &first,
                                          const std::exception_ptr &second) noexcept {
  const auto prior = patch_failure_priority(first), next = patch_failure_priority(second);
  if (next > prior)
    return second;
  return prior == FailurePriority::ordinary ? std::exception_ptr{} : first;
}

void PatchFileOps::link_exclusive(const fs::path &from, const fs::path &to) const {
  if (::link(from.c_str(), to.c_str()))
    io_error("Cannot create exclusive patch link at", to);
}
void PatchFileOps::retire(const fs::path &from, const fs::path &private_name) const {
  if (::rename(from.c_str(), private_name.c_str()))
    io_error("Cannot retire patch file", from);
}
void PatchFileOps::sync_directory(const fs::path &path) const {
  Descriptor directory(::open(path.c_str(), O_RDONLY | O_NOFOLLOW));
  if (directory.fd < 0 || ::fsync(directory.fd))
    io_error("Sync patch directory", path);
}
std::string PatchFileOps::read_acl(int fd, const fs::path &path) const {
#ifdef __APPLE__
  return acl_text(fd, path);
#elif defined(__linux__)
  return linux_attribute(fd, path, access_acl).value_or(std::string{});
#else
  (void)fd;
  (void)path;
  return {};
#endif
}
#ifdef __linux__
std::optional<std::string> PatchFileOps::read_selinux_label(int fd, const fs::path &path) const {
  return linux_attribute(fd, path, selinux_label);
}
#endif
void PatchFileOps::preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged,
                                     int staged_fd, const Cancellation &cancel) const {
#ifdef __APPLE__
  // Apple's copyfile can silently skip some attributes. Copy and check each named value.
  const auto names = attr_names(source_fd, source);
  const auto inherited = attr_names(staged_fd, staged);
  for (const auto &name : inherited) {
    if (!names.count(name) && ::fremovexattr(staged_fd, name.c_str(), 0)) {
      const int failure = errno;
      metadata_error("Remove inherited attribute " + name + " on", staged, failure);
    }
  }
  for (const auto &name : names) {
    cancel.check();
    if (name == "com.apple.ResourceFork") {
      copy_fork(source, staged, cancel);
    } else {
      const auto value = attribute(source_fd, name, source);
      if ((!inherited.count(name) || attribute(staged_fd, name, staged) != value) &&
          ::fsetxattr(staged_fd, name.c_str(), value.data(), value.size(), 0, 0)) {
        const int failure = errno;
        metadata_error("Copy attribute " + name + " to", staged, failure);
      }
    }
  }
#elif defined(__linux__)
  cancel.check();
  preserve_linux_attributes(source, source_fd, staged, staged_fd, cancel);
  const auto source_acl = linux_attribute(source_fd, source, access_acl);
  const auto staged_acl = linux_attribute(staged_fd, staged, access_acl);
  if (source_acl != staged_acl) {
    if (source_acl) {
      if (::fsetxattr(staged_fd, access_acl, source_acl->data(), source_acl->size(), 0))
        io_error("Copy patch access ACL to", staged);
    } else if (::fremovexattr(staged_fd, access_acl)) {
      io_error("Remove inherited patch access ACL from", staged);
    }
  }
#else
  (void)source;
  (void)source_fd;
  (void)staged;
  (void)staged_fd;
  cancel.check();
#endif
}

void publish_native_patch(const std::vector<PatchChange> &changes, const Cancellation &cancel,
                          const PatchFileOps &ops) {
  // Each operation owns its recovery names, but multiple names can address one
  // source inode. Share its verified ctime through forward and reverse operations.
  SourceVersions sources;
  CreatedParents parents;
  cancel.check();
  std::vector<Prepared> prepared;
  prepared.reserve(changes.size());
  constexpr std::string_view fallback_heading =
      "Patch rollback needs attention (detailed report unavailable):";
  constexpr std::string_view primary_label = "\nOriginal failure: ";
  constexpr size_t primary_limit = 256;
  size_t fallback_size = fallback_heading.size() + primary_label.size() + primary_limit;
  for (const auto &change : changes) {
    cancel.check();
    prepared.emplace_back(change, ops);
    prepared.back().prepare(sources, parents, cancel);
    prepared.back().prepare_recovery();
    for (const auto *entry : prepared.back().recovery_entries())
      if (entry)
        fallback_size +=
            1 + max_restore_label + entry->location.size() + entry->before_image.size();
  }
  auto fallback = std::make_shared<std::string>(fallback_heading);
  fallback->resize(fallback_size);
  IncompletePatchRollback fallback_error("Patch rollback needs attention", 1, {}, {}, fallback);
  try {
    // Each commit checks cancellation before its final directory sync. Once
    // that sync succeeds, a pending request applies to the next operation.
    for (auto &operation : prepared) {
      cancel.check();
      operation.commit(cancel);
    }
  } catch (...) {
    const auto primary = std::current_exception();
    auto deferred = stronger_patch_failure({}, primary);
    bool incomplete = false;
    for (auto it = prepared.rbegin(); it != prepared.rend(); ++it) {
      try {
        it->rollback();
      } catch (...) {
        if (it->backup)
          it->backup->keep();
        it->undo.failure = std::current_exception();
      }
      for (const auto *entry : it->recovery_entries())
        if (entry && entry->failure) {
          incomplete = true;
          deferred = stronger_patch_failure(deferred, entry->failure);
        }
    }
    if (!incomplete)
      std::rethrow_exception(primary);
    std::optional<IncompletePatchRollback> detailed;
    try {
      std::string message;
      const auto append_reason = [&](const char *reason) { message += reason; };
      describe_failure(primary, append_reason);
      message += "\nPatch rollback needs attention:";
      for (auto it = prepared.rbegin(); it != prepared.rend(); ++it)
        for (const auto *entry : it->recovery_entries())
          if (entry && entry->failure) {
            message += '\n';
            message += entry->operation;
            message += entry->location;
            message += ": ";
            describe_failure(entry->failure, append_reason);
            message += entry->before_image;
          }
      detailed.emplace(std::move(message), patch_failure_code(primary, deferred), primary,
                       deferred);
    } catch (...) {
      // These strings and the exception were allocated before any public name changed.
      auto *out = fallback->data() + fallback_heading.size();
      out = std::copy(primary_label.begin(), primary_label.end(), out);
      describe_failure(primary, [&](const char *reason) {
        for (size_t i = 0; i < primary_limit && reason[i]; ++i) {
          const auto byte = static_cast<unsigned char>(reason[i]);
          *out++ = byte >= 0x20 && byte <= 0x7e ? reason[i] : '?';
        }
      });
      for (auto it = prepared.rbegin(); it != prepared.rend(); ++it)
        for (const auto *entry : it->recovery_entries())
          if (entry && entry->failure) {
            *out++ = '\n';
            out = std::copy(entry->operation.begin(), entry->operation.end(), out);
            out = std::copy(entry->location.begin(), entry->location.end(), out);
            out = std::copy(entry->before_image.begin(), entry->before_image.end(), out);
          }
      if (out != fallback->data() + fallback->size())
        *out = '\0';
      deferred = stronger_patch_failure(deferred, std::current_exception());
      fallback_error.code = patch_failure_code(primary, deferred);
      fallback_error.cause = primary;
      fallback_error.fatal_failure = deferred;
      throw fallback_error;
    }
    throw *detailed;
  }
  parents.commit();
}

void FileSystem::publish_patch(const std::vector<PatchChange> &, const Cancellation &) {
  throw Error("This filesystem cannot publish patches safely");
}
void NativeFileSystem::publish_patch(const std::vector<PatchChange> &changes,
                                     const Cancellation &cancel) {
  publish_native_patch(changes, cancel, PatchFileOps{});
}
} // namespace codet
