#include "codet/patch.hpp"
#include "codet/support.hpp"
#include "process_helper.hpp"
#include "temp.hpp"
#include <array>
#include <fstream>
#include <gtest/gtest.h>
#include <sys/stat.h>
#ifdef __APPLE__
#include <sys/acl.h>
#elif defined(__linux__)
#include <endian.h>
#include <linux/posix_acl.h>
#include <linux/posix_acl_xattr.h>
#endif
#if defined(__APPLE__) || defined(__linux__)
#include <sys/xattr.h>
#endif

using namespace codet;
namespace {
struct ControlledPatchOps : PatchFileOps {
  mutable fs::path last_capture;
  std::function<void(const std::string &, const fs::path &)> before = [](const auto &,
                                                                         const auto &) {};
  std::function<void(const fs::path &)> after_link = [](const auto &) {};
  std::function<void(const fs::path &, const fs::path &)> before_retire = [](const auto &,
                                                                             const auto &) {};
  std::function<void(const fs::path &)> after_retire = [](const auto &) {};
  std::function<void(const fs::path &)> after_sync = [](const auto &) {};
  void link_exclusive(const fs::path &from, const fs::path &to) const override {
    before("link", to);
    PatchFileOps::link_exclusive(from, to);
    after_link(to);
  }
  void retire(const fs::path &from, const fs::path &private_name) const override {
    before_retire(from, private_name);
    before("remove", from);
    PatchFileOps::retire(from, private_name);
    last_capture = private_name;
    after_retire(from);
  }
  void sync_directory(const fs::path &path) const override {
    before("sync", path);
    PatchFileOps::sync_directory(path);
    after_sync(path);
  }
  void preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged,
                         int staged_fd, const Cancellation &cancel) const override {
    before("metadata", staged);
    PatchFileOps::preserve_metadata(source, source_fd, staged, staged_fd, cancel);
  }
};

mode_t permissions(const fs::path &p) {
  struct stat st {};
  return ::stat(p.c_str(), &st) ? 0 : static_cast<mode_t>(st.st_mode & 0777);
}
PatchChange move_file(const fs::path &source, const fs::path &destination) {
  return {source, destination, digest("original\n"), "edited\n"};
}
} // namespace

namespace codet::test {
int patch_child(const fs::path &source, const fs::path &dest, const std::string &step) {
  NativeFileSystem files;
  Cancellation cancel;
  if (step == "unreadable-add-rollback") {
    ::umask(0400);
    const auto late = dest.parent_path() / "late";
    bool visible = false, readable = false, failed_late = false;
    ControlledPatchOps fault;
    fault.after_link = [&](const auto &path) {
      if (path == dest) {
        visible = permissions(dest) == 0244;
        readable = ::access(dest.c_str(), R_OK) == 0;
      }
    };
    fault.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == late) {
        failed_late = true;
        throw Error("injected later failure");
      }
    };
    try {
      publish_native_patch({{{}, dest, {}, "created\n"}, {{}, late, {}, "later\n"}}, cancel, fault);
    } catch (const Error &error) {
      const std::string message = error.what();
      if (visible && failed_late && !fs::exists(late) &&
          (readable ? !fs::exists(dest)
                    : fs::exists(dest) &&
                          message.find("Cannot verify unreadable patch addition for rollback: " +
                                       dest.string()) != std::string::npos))
        return 0;
      throw;
    }
    return 2;
  }
  if (step == "mask077" || step == "mask022" || step == "mask400") {
    ::umask(step == "mask400" ? 0400 : step == "mask077" ? 0077 : 0022);
    files.publish_patch({{{}, dest, {}, "created\n"}}, cancel);
    return 0;
  }
  ControlledPatchOps ops;
  ops.before = [&](const auto &operation, const auto &path) {
    if ((step == "unpublished" && operation == "link" && path == dest) ||
        (step == "update-captured" && operation == "link" && path == source &&
         !fs::exists(source)) ||
        (step == "published" && operation == "remove" && path == source) ||
        (step == "retired" && operation == "sync" && path == source.parent_path() &&
         !fs::exists(source)))
      ::_exit(61);
  };
  publish_native_patch({move_file(source, dest)}, cancel, ops);
  return 2;
}
} // namespace codet::test

namespace {
TEST(PatchPublication, TerminationAtMoveBoundariesAlwaysLeavesCompleteFile) {
  for (bool nested : {false, true}) {
    for (const auto &step : {"unpublished", "published", "retired"}) {
      SCOPED_TRACE(std::string(step) + (nested ? " nested" : " same directory"));
      TempDirectory dir;
      NativeFileSystem files;
      const auto src = dir.root / "source";
      const auto dst = dir.root / (nested ? "new/deep/destination" : "destination");
      files.atomic_write(src, "original\n");
      ASSERT_EQ(::chmod(src.c_str(), 0751), 0);
      const auto pid =
          test::start_helper({"--codet-patch-helper", src.string(), dst.string(), step});
      int status = 0;
      ASSERT_TRUE(test::wait_helper(pid, status));
      ASSERT_TRUE(WIFEXITED(status));
      ASSERT_EQ(WEXITSTATUS(status), 61);
      EXPECT_EQ(fs::exists(src), std::string(step) != "retired");
      EXPECT_EQ(fs::exists(dst), std::string(step) != "unpublished");
      if (fs::exists(src)) {
        EXPECT_EQ(files.read(src), "original\n");
      }
      if (fs::exists(dst)) {
        EXPECT_EQ(files.read(dst), "edited\n");
        EXPECT_EQ(permissions(dst), 0751);
      }
    }
  }
}

TEST(PatchPublication, InterruptedInPlaceUpdateRetainsCapturedOriginal) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto target = dir.root / "file";
  files.atomic_write(target, "original\n");
  ASSERT_EQ(::chmod(target.c_str(), 0751), 0);
  struct stat expected {};
  ASSERT_EQ(::lstat(target.c_str(), &expected), 0);
  const auto pid = test::start_helper(
      {"--codet-patch-helper", target.string(), target.string(), "update-captured"});
  int status = 0;
  ASSERT_TRUE(test::wait_helper(pid, status));
  ASSERT_TRUE(WIFEXITED(status));
  ASSERT_EQ(WEXITSTATUS(status), 61);
  EXPECT_FALSE(fs::exists(target));
  size_t captures = 0;
  for (const auto &stage : fs::directory_iterator(dir.root)) {
    if (stage.path().filename().string().rfind(".codet-patch-", 0) != 0)
      continue;
    const auto captured = stage.path() / "retired";
    if (!fs::exists(captured))
      continue;
    ++captures;
    struct stat actual {};
    ASSERT_EQ(::lstat(captured.c_str(), &actual), 0);
    EXPECT_EQ(actual.st_dev, expected.st_dev);
    EXPECT_EQ(actual.st_ino, expected.st_ino);
    EXPECT_EQ(permissions(captured), 0751);
    EXPECT_EQ(files.read(captured), "original\n");
  }
  EXPECT_EQ(captures, 1u);
}

TEST(PatchPublication, OperatingSystemAppliesUmaskToNewFiles) {
  for (const auto &[mask, expected] :
       std::map<std::string, mode_t>{{"mask077", 0600}, {"mask022", 0644}, {"mask400", 0244}}) {
    TempDirectory dir;
    const auto target = dir.root / "new";
    int status = 0;
    const auto pid = test::start_helper({"--codet-patch-helper", "-", target.string(), mask});
    ASSERT_TRUE(test::wait_helper(pid, status));
    ASSERT_TRUE(WIFEXITED(status));
    ASSERT_EQ(WEXITSTATUS(status), 0);
    EXPECT_EQ(permissions(target), expected);
  }
}
TEST(PatchPublication, RollbackReportsAnAdditionThatItsUmaskMakesUnverifiable) {
  TempDirectory dir;
  const auto target = dir.root / "added";
  const auto pid =
      test::start_helper({"--codet-patch-helper", "-", target.string(), "unreadable-add-rollback"});
  int status = 0;
  ASSERT_TRUE(test::wait_helper(pid, status));
  ASSERT_TRUE(WIFEXITED(status));
  ASSERT_EQ(WEXITSTATUS(status), 0);
  if (fs::exists(target)) {
    EXPECT_EQ(permissions(target), 0244);
    ASSERT_EQ(::chmod(target.c_str(), 0600), 0);
    EXPECT_EQ(NativeFileSystem{}.read(target), "created\n");
  }
}
TEST(PatchPublication, EditingSpecialModeStopsBeforeAnyReplacement) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto source = dir.root / "source", dest = dir.root / "destination";
  files.atomic_write(source, "original\n");
  ASSERT_EQ(::chmod(source.c_str(), 01751), 0);
  EXPECT_THROW(files.publish_patch({move_file(source, dest)}, Cancellation{}), Error);
  struct stat st {};
  ASSERT_EQ(::lstat(source.c_str(), &st), 0);
  EXPECT_EQ(st.st_mode & 07777, 01751);
  EXPECT_EQ(files.read(source), "original\n");
  EXPECT_FALSE(fs::exists(dest));
}
struct InspectFirstPublication : PatchFileOps {
  fs::path destination;
  mode_t expected_mode;
  mutable bool observed = false;
  InspectFirstPublication(fs::path path, mode_t mode)
      : destination(std::move(path)), expected_mode(mode) {}
  void link_exclusive(const fs::path &from, const fs::path &to) const override {
    PatchFileOps::link_exclusive(from, to);
    if (to == destination) {
      observed = true;
      EXPECT_EQ(permissions(to), expected_mode);
    }
  }
};
TEST(PatchPublication, EditedMoveHasFinalPermissionsWhenLinkBecomesVisible) {
  for (mode_t mode : std::array<mode_t, 2>{0600, 0751}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", dst = dir.root / "destination";
    files.atomic_write(src, "original\n");
    ASSERT_EQ(::chmod(src.c_str(), mode), 0);
    InspectFirstPublication observe(dst, mode);
    publish_native_patch({move_file(src, dst)}, Cancellation{}, observe);
    EXPECT_TRUE(observe.observed);
    EXPECT_EQ(permissions(dst), mode);
  }
}
TEST(PatchPublication, CompetingFileAtPublicationIsNeverReplaced) {
  for (bool move : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", dst = dir.root / "destination";
    files.atomic_write(src, "original\n");
    ControlledPatchOps ops;
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == dst)
        files.atomic_write(dst, "independent\n", true);
    };
    const auto change = move ? move_file(src, dst) : PatchChange{{}, dst, {}, "edited\n"};
    EXPECT_THROW(publish_native_patch({change}, Cancellation{}, ops), Error);
    EXPECT_EQ(files.read(src), "original\n");
    EXPECT_EQ(files.read(dst), "independent\n");
    EXPECT_EQ(permissions(dst), 0600);
  }
}
TEST(PatchPublication, FailedBatchRemovesOnlyOwnedEmptyParents) {
  for (const std::string mode : {"prepare", "commit", "occupied", "replaced"}) {
    SCOPED_TRACE(mode);
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto base = dir.root / "existing", parent = base / "new", nested = parent / "nested";
    const auto dst = nested / "added", moved = base / "moved";
    fs::create_directory(base);
    bool injected = false;
    ops.before = [&](const std::string &operation, const fs::path &path) {
      if (mode == "commit" && operation == "link" && path == dst) {
        injected = true;
        throw Error("injected commit error");
      }
      if (mode == "commit" || operation != "sync" || path != base || injected)
        return;
      injected = true;
      if (mode == "occupied")
        files.atomic_write(parent / "writer", "kept");
      if (mode == "replaced") {
        fs::rename(parent, moved);
        fs::create_directory(parent);
      }
      throw Error("injected prepare error");
    };
    EXPECT_THROW(publish_native_patch({{{}, dst, {}, "added"}}, Cancellation{}, ops), Error);
    ASSERT_TRUE(injected);
    EXPECT_FALSE(fs::exists(dst));
    EXPECT_TRUE(fs::is_directory(base));
    if (mode == "occupied")
      EXPECT_EQ(files.read(parent / "writer"), "kept");
    else if (mode == "replaced") {
      EXPECT_TRUE(fs::is_directory(parent));
      EXPECT_TRUE(fs::is_directory(moved));
    } else
      EXPECT_FALSE(fs::exists(parent));
  }
}

TEST(PatchPublication, InPlaceUpdatePreservesReplacementBetweenCheckAndRename) {
  for (bool during_rollback : {false, true}) {
    SCOPED_TRACE(during_rollback ? "rollback" : "commit");
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto target = dir.root / "file", competitor = dir.root / "independent",
               late = dir.root / "later";
    files.atomic_write(target, "original\n", true);
    files.atomic_write(competitor, "competing edit\n");
    ASSERT_EQ(::chmod(competitor.c_str(), 0640), 0);
    struct stat expected {};
    ASSERT_EQ(::lstat(competitor.c_str(), &expected), 0);
    bool failed_later = false, replaced = false;
    ops.before = [&](const auto &operation, const auto &path) {
      if (operation == "link" && path == late) {
        failed_later = true;
        throw Error("later patch failure");
      }
      if (operation == "remove" && path == target && failed_later == during_rollback && !replaced) {
        EXPECT_EQ(files.read(target), during_rollback ? "edited\n" : "original\n");
        fs::rename(competitor, target);
        replaced = true;
      }
    };
    std::vector<PatchChange> changes{move_file(target, target)};
    if (during_rollback)
      changes.push_back({{}, late, {}, "later\n"});
    std::string error;
    try {
      publish_native_patch(changes, Cancellation{}, ops);
    } catch (const Error &e) {
      error = e.what();
    }
    ASSERT_TRUE(replaced);
    EXPECT_EQ(failed_later, during_rollback);
    EXPECT_NE(error.find(target.string()), std::string::npos) << error;
    EXPECT_FALSE(fs::exists(late));
    struct stat actual {};
    ASSERT_EQ(::lstat(target.c_str(), &actual), 0);
    EXPECT_EQ(actual.st_dev, expected.st_dev);
    EXPECT_EQ(actual.st_ino, expected.st_ino);
    EXPECT_EQ(permissions(target), 0640);
    EXPECT_EQ(files.read(target), "competing edit\n");
  }
}

TEST(PatchPublication, InPlaceUpdateKeepsClaimantAndReportsCapturedFile) {
  for (bool replace_before_capture : {false, true}) {
    SCOPED_TRACE(replace_before_capture ? "racing restoration" : "racing publication");
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto target = dir.root / "file", replacement = dir.root / "replacement",
               claimant = dir.root / "claimant";
    files.atomic_write(target, "original\n", true);
    files.atomic_write(replacement, "first competing edit\n", true);
    files.atomic_write(claimant, "new occupant\n");
    struct stat captured {};
    ASSERT_EQ(::lstat((replace_before_capture ? replacement : target).c_str(), &captured), 0);
    bool claimed = false;
    ops.before = [&](const auto &operation, const auto &path) {
      if (path != target)
        return;
      if (operation == "remove" && replace_before_capture)
        fs::rename(replacement, target);
      if (operation == "link" && !claimed) {
        fs::create_hard_link(claimant, target);
        claimed = true;
      }
    };
    std::string error;
    try {
      publish_native_patch({move_file(target, target)}, Cancellation{}, ops);
    } catch (const Error &e) {
      error = e.what();
    }
    ASSERT_TRUE(claimed);
    ASSERT_TRUE(fs::equivalent(claimant, target));
    EXPECT_EQ(files.read(target), "new occupant\n");
    bool recovery_reported = false;
    for (const auto &entry : fs::recursive_directory_iterator(dir.root)) {
      const auto &path = entry.path();
      if (path.parent_path() == dir.root || !entry.is_regular_file() ||
          error.find(path.string()) == std::string::npos)
        continue;
      struct stat retained {};
      ASSERT_EQ(::lstat(path.c_str(), &retained), 0);
      if (retained.st_dev == captured.st_dev && retained.st_ino == captured.st_ino) {
        EXPECT_EQ(files.read(path),
                  replace_before_capture ? "first competing edit\n" : "original\n");
        recovery_reported = true;
      }
    }
    EXPECT_TRUE(recovery_reported) << error;
  }
}

TEST(PatchPublication, RetirementLeavesCompetingDirectoryAtItsPublicName) {
  for (std::string action : {"update", "delete", "move", "undo-update", "undo-add", "undo-move"}) {
    SCOPED_TRACE(action);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", dest = dir.root / "destination",
               late = dir.root / "later", saved = dir.root / "saved";
    files.atomic_write(src, "original\n");
    const bool rollback = action.find("undo-") == 0;
    auto change = move_file(src, src);
    if (action == "delete")
      change.destination.clear();
    if (action == "move" || action == "undo-move")
      change.destination = dest;
    if (action == "undo-add")
      change = {{}, dest, {}, "edited\n"};
    const auto target = rollback ? change.destination : src;
    std::vector<PatchChange> changes{change};
    if (rollback)
      changes.push_back({{}, late, {}, "later\n"});
    bool failed_late = false, replaced = false, inspected_slot = false;
    ControlledPatchOps ops;
    ops.before_retire = [&](const auto &from, const auto &slot) {
      if (from != target || failed_late != rollback)
        return;
      struct stat reserved {};
      ASSERT_EQ(::lstat(slot.c_str(), &reserved), 0);
      ASSERT_TRUE(S_ISREG(reserved.st_mode));
      for (const auto &entry : fs::directory_iterator("/dev/fd")) {
        struct stat open_file {};
        if (!::fstat(std::stoi(entry.path().filename().string()), &open_file)) {
          EXPECT_FALSE(open_file.st_dev == reserved.st_dev && open_file.st_ino == reserved.st_ino)
              << "Retirement slot is still open at rename: " << slot;
        }
      }
      inspected_slot = true;
    };
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == late) {
        failed_late = true;
        throw Error("injected later failure");
      }
      if (op == "remove" && path == target && failed_late == rollback) {
        fs::rename(target, saved);
        fs::create_directory(target);
        files.atomic_write(target / "child", "independent\n");
        replaced = true;
      }
    };
    EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
    ASSERT_TRUE(inspected_slot);
    ASSERT_TRUE(replaced);
    EXPECT_EQ(failed_late, rollback);
    ASSERT_TRUE(fs::is_directory(target));
    EXPECT_EQ(files.read(target / "child"), "independent\n");
    EXPECT_EQ(files.read(saved), rollback ? "edited\n" : "original\n");
  }
}

TEST(PatchPublication, AliasedSourcesShareVerifiedVersionsAcrossPublicationAndRollback) {
  for (std::string result : {"success", "rollback", "independent-edit"}) {
    SCOPED_TRACE(result);
    TempDirectory dir;
    NativeFileSystem files;
    const auto a = dir.root / "a", b = dir.root / "b", moved = dir.root / "moved",
               late = dir.root / "later";
    files.atomic_write(a, "original\n", true);
    fs::create_hard_link(a, b);
    std::vector<PatchChange> changes{move_file(a, a), {b, moved, digest("original\n"), "moved\n"}};
    if (result == "rollback")
      changes.push_back({{}, late, {}, "later\n"});
    ControlledPatchOps ops;
    bool reached = false;
    ops.after_link = [&](const auto &to) {
      if (result == "independent-edit" && to == a) {
        // Edit the old inode through its remaining public name.
        std::ofstream writer(b);
        writer << "independent\n";
        writer.close();
        EXPECT_TRUE(writer);
        reached = true;
      }
    };
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == late) {
        EXPECT_EQ(files.read(a), "edited\n");
        EXPECT_FALSE(fs::exists(b));
        EXPECT_EQ(files.read(moved), "moved\n");
        reached = true;
        throw Error("injected later failure");
      }
    };
    if (result == "success") {
      ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
      EXPECT_EQ(files.read(a), "edited\n");
      EXPECT_FALSE(fs::exists(b));
      EXPECT_EQ(files.read(moved), "moved\n");
    } else {
      EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
      ASSERT_TRUE(reached);
      EXPECT_FALSE(fs::exists(moved));
      EXPECT_FALSE(fs::exists(late));
      if (result == "rollback") {
        EXPECT_TRUE(fs::equivalent(a, b));
        EXPECT_EQ(files.read(a), "original\n");
      } else {
        EXPECT_EQ(files.read(a), "edited\n");
        EXPECT_EQ(files.read(b), "independent\n");
      }
    }
  }
}

TEST(PatchPublication, IndependentChmodAfterLinkSurvivesRollback) {
  for (bool change_mode : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto target = dir.root / "target", late = dir.root / "late";
    files.atomic_write(target, "original\n", true);
    ControlledPatchOps ops;
    bool published = false, failed_late = false;
    ops.after_link = [&](const auto &path) {
      if (path == target && !published) {
        EXPECT_EQ(files.read(path), "edited\n");
        published = true;
        if (change_mode) {
          EXPECT_EQ(::chmod(path.c_str(), 0640), 0);
        }
      }
    };
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == late) {
        failed_late = true;
        throw Error("injected later failure");
      }
    };
    try {
      publish_native_patch({move_file(target, target), {{}, late, {}, "later"}}, Cancellation{},
                           ops);
      FAIL() << "expected patch failure";
    } catch (const Error &error) {
      if (change_mode) {
        const std::string message = error.what();
        EXPECT_NE(message.find("before-image: "), std::string::npos) << message;
      }
    }
    EXPECT_TRUE(published);
    EXPECT_EQ(failed_late, !change_mode);
    EXPECT_EQ(files.read(target), change_mode ? "edited\n" : "original\n");
    EXPECT_EQ(permissions(target), change_mode ? 0640 : 0600);
    EXPECT_FALSE(fs::exists(late));
  }
}

TEST(PatchPublication, AliasRollbackSurvivesFailedPublicationOfAnotherAlias) {
  for (bool claimant : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto a = dir.root / "a", b = dir.root / "b";
    files.atomic_write(a, "original\n");
    fs::create_hard_link(a, b);
    bool failed = false;
    ControlledPatchOps ops;
    ops.before = [&](const auto &op, const auto &path) {
      if (!failed && op == "link" && path == b) {
        EXPECT_EQ(files.read(a), "edited\n");
        EXPECT_FALSE(fs::exists(b));
        failed = true;
        if (claimant)
          files.atomic_write(b, "independent\n");
        throw Error("injected link failure");
      }
    };
    EXPECT_THROW(publish_native_patch({move_file(a, a), move_file(b, b)}, Cancellation{}, ops),
                 Error);
    ASSERT_TRUE(failed);
    EXPECT_EQ(files.read(a), "original\n");
    EXPECT_EQ(files.read(b), claimant ? "independent\n" : "original\n");
    EXPECT_EQ(fs::equivalent(a, b), !claimant);
  }
}

TEST(PatchPublication, OpenWriterKeepsTheReplacedInode) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto path = dir.root / "file";
  files.atomic_write(path, "original\n");
  std::fstream writer(path, std::ios::in | std::ios::out | std::ios::binary);
  ASSERT_TRUE(writer);
  ASSERT_NO_THROW(files.publish_patch({move_file(path, path)}, Cancellation{}));
  writer.seekp(0, std::ios::end);
  writer << "late write\n" << std::flush;
  ASSERT_TRUE(writer);
  writer.seekg(0);
  EXPECT_EQ(std::string(std::istreambuf_iterator<char>(writer), {}), "original\nlate write\n");
  EXPECT_EQ(files.read(path), "edited\n");
}

TEST(PatchPublication, CancellationWhileRestoringACaptureReportsBothVersions) {
  for (bool during_capture : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto path = dir.root / "file";
    files.atomic_write(path, "original\n");
    ControlledPatchOps ops;
    Cancellation cancel;
    ops.after_retire = [&](const auto &from) {
      ASSERT_EQ(from, path);
      files.atomic_write(path, "independent\n");
      if (during_capture)
        cancel.requested = true;
    };
    // Exercise cancellation both in capture verification and while claiming the
    // destination. The exclusive recovery link then encounters the new occupant.
    if (!during_capture)
      ops.before = [&](const auto &op, const auto &to) {
        if (op == "link" && to == path && !cancel.requested.exchange(true))
          cancel.check();
      };
    try {
      publish_native_patch({move_file(path, path)}, cancel, ops);
      FAIL() << "expected cancellation";
    } catch (const Error &error) {
      EXPECT_EQ(error.code, 130);
      EXPECT_TRUE(cancel.requested);
      ASSERT_FALSE(ops.last_capture.empty());
      const std::string message = error.what();
      EXPECT_NE(message.find("; retained at " + ops.last_capture.string()), std::string::npos)
          << message;
    }
    EXPECT_EQ(files.read(path), "independent\n");
    EXPECT_EQ(files.read(ops.last_capture), "original\n");
  }
}

TEST(PatchPublication, CancellationOfFinalAliasRestoresWholeBatch) {
  for (bool cancel_at_capture : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto a = dir.root / "a", b = dir.root / "b";
    files.atomic_write(a, "original\n");
    fs::create_hard_link(a, b);
    ControlledPatchOps ops;
    Cancellation cancel;
    auto interrupt = [&](const auto &path) {
      if (path == b && !cancel.requested) {
        EXPECT_EQ(files.read(a), "edited\n");
        cancel.requested = true;
      }
    };
    if (cancel_at_capture)
      ops.after_retire = interrupt;
    else
      ops.after_link = interrupt;
    try {
      publish_native_patch({move_file(a, a), move_file(b, b)}, cancel, ops);
      FAIL() << "expected cancellation";
    } catch (const Error &error) {
      EXPECT_EQ(error.code, 130);
      EXPECT_TRUE(cancel.requested);
      EXPECT_EQ(std::string(error.what()).find("rollback needs attention"), std::string::npos)
          << error.what();
    }
    EXPECT_TRUE(fs::equivalent(a, b));
    EXPECT_EQ(files.read(a), "original\n");
  }
}

TEST(PatchPublication, CancellationBoundaryIsTheCheckBeforeTheFinalDirectorySync) {
  for (std::string action : {"add", "update", "move", "delete"}) {
    for (std::string phase : {"before", "during", "after", "sync-failure"}) {
      SCOPED_TRACE(action + " " + phase);
      TempDirectory dir;
      NativeFileSystem files;
      const auto source = dir.root / "source", dest = dir.root / "other/destination",
                 earlier = dir.root / "earlier";
      fs::create_directory(dest.parent_path());
      PatchChange change = move_file(source, dest);
      if (action == "add")
        change.source.clear();
      else
        files.atomic_write(source, "original\n");
      if (action == "update")
        change.destination = source;
      if (action == "delete")
        change.destination.clear();
      const bool retire_source = action == "move" || action == "delete";
      const auto final_parent = (retire_source ? source : change.destination).parent_path();
      ControlledPatchOps ops;
      Cancellation cancel;
      bool reached_name_change = false, entered_sync = false, finished_sync = false;
      auto mark_name_change = [&] {
        reached_name_change = true;
        if (phase == "before")
          cancel.requested = true;
      };
      ops.after_link = [&](const auto &path) {
        if (!reached_name_change && !retire_source && path == change.destination)
          mark_name_change();
      };
      ops.after_retire = [&](const auto &path) {
        if (!reached_name_change && retire_source && path == source)
          mark_name_change();
      };
      // Recovery also syncs this directory. Identify the forward sync by its
      // published name(s), including a Move across different parent directories.
      auto is_forward_sync = [&](const fs::path &parent) {
        if (!reached_name_change || parent != final_parent)
          return false;
        if (retire_source)
          return !fs::exists(source);
        return fs::exists(change.destination) && files.read(change.destination) == "edited\n";
      };
      ops.before = [&](const auto &op, const auto &path) {
        if (op != "sync" || entered_sync || !is_forward_sync(path))
          return;
        entered_sync = true;
        if (phase == "during" || phase == "sync-failure")
          cancel.requested = true;
        if (phase == "sync-failure")
          throw Error("injected final directory sync failure", 74);
      };
      ops.after_sync = [&](const auto &path) {
        if (entered_sync && !finished_sync && is_forward_sync(path)) {
          finished_sync = true;
          if (phase == "after")
            cancel.requested = true;
        }
      };
      int code = 0;
      try {
        publish_native_patch({{{}, earlier, {}, "earlier\n"}, change}, cancel, ops);
      } catch (const Error &error) {
        code = error.code;
        if (phase == "sync-failure") {
          EXPECT_STREQ(error.what(), "injected final directory sync failure");
        }
      }
      const bool committed = phase == "during" || phase == "after";
      EXPECT_TRUE(reached_name_change);
      EXPECT_TRUE(cancel.requested);
      EXPECT_EQ(entered_sync, phase != "before");
      EXPECT_EQ(finished_sync, committed);
      EXPECT_EQ(code, committed ? 0 : phase == "before" ? 130 : 74);
      EXPECT_EQ(fs::exists(earlier), committed);
      if (committed && !change.destination.empty()) {
        EXPECT_EQ(files.read(change.destination), "edited\n");
      } else if (change.destination != change.source && !change.destination.empty()) {
        EXPECT_FALSE(fs::exists(change.destination));
      }
      if (!committed && !change.source.empty()) {
        EXPECT_EQ(files.read(source), "original\n");
      } else if (committed && retire_source) {
        EXPECT_FALSE(fs::exists(source));
      }
    }
  }
}

TEST(PatchPublication, RecoveryDiagnosticIdentifiesTheFailedRestorationStep) {
  for (std::string step : {"link", "verify", "sync"}) {
    SCOPED_TRACE(step);
    TempDirectory dir;
    NativeFileSystem files;
    const auto path = dir.root / "file";
    files.atomic_write(path, "original\n", true);
    ControlledPatchOps ops;
    int attempts = 0;
    bool linked = false, failed_sync = false;
    ops.before = [&](const auto &op, const auto &to) {
      if (op == "link" && to == path && ++attempts == 1) {
        EXPECT_FALSE(fs::exists(path));
        if (step == "link")
          files.atomic_write(path, "independent\n");
        throw Error("injected publication failure", 73);
      }
      if (op == "sync" && linked && step == "sync") {
        EXPECT_EQ(to, path.parent_path());
        failed_sync = true;
        throw Error("injected directory sync failure");
      }
    };
    ops.after_link = [&](const auto &to) {
      if (to == path) {
        linked = true;
        EXPECT_TRUE(fs::equivalent(to, ops.last_capture));
        if (step == "verify")
          files.atomic_write(path, "independent\n");
      }
    };
    try {
      publish_native_patch({move_file(path, path)}, Cancellation{}, ops);
      FAIL() << "expected publication failure";
    } catch (const Error &error) {
      EXPECT_EQ(error.code, 73);
      const char *context = step == "link" ? "Could not link captured file at "
                            : step == "verify"
                                ? "Could not verify restored link at "
                                : "Could not sync directory after restoring link at ";
      const std::string message = error.what();
      EXPECT_NE(message.find("injected publication failure"), std::string::npos) << message;
      ASSERT_FALSE(ops.last_capture.empty());
      EXPECT_NE(message.find(context + path.string() + "; retained at " +
                             ops.last_capture.string() + ": "),
                std::string::npos)
          << message;
    }
    EXPECT_EQ(attempts, 2);
    EXPECT_EQ(linked, step != "link");
    EXPECT_EQ(failed_sync, step == "sync");
    EXPECT_EQ(files.read(ops.last_capture), "original\n");
    EXPECT_EQ(permissions(ops.last_capture), 0600);
    EXPECT_EQ(fs::equivalent(path, ops.last_capture), step == "sync");
    EXPECT_EQ(files.read(path), step == "sync" ? "original\n" : "independent\n");
  }
}

TEST(PatchPublication, CancellationAfterAnIntermediateSyncRestoresTheEarlierWrite) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto first = dir.root / "first", next = dir.root / "next";
  ControlledPatchOps ops;
  Cancellation cancel;
  bool first_synced = false, next_attempted = false;
  ops.after_sync = [&](const auto &path) {
    if (path == dir.root && fs::exists(first) && !first_synced) {
      EXPECT_EQ(files.read(first), "first\n");
      first_synced = true;
      cancel.requested = true;
    }
  };
  ops.before = [&](const auto &op, const auto &path) {
    if (op == "link" && path == next)
      next_attempted = true;
  };
  try {
    publish_native_patch({{{}, first, {}, "first\n"}, {{}, next, {}, "next\n"}}, cancel, ops);
    FAIL() << "expected cancellation";
  } catch (const Error &error) {
    EXPECT_EQ(error.code, 130);
  }
  EXPECT_TRUE(first_synced);
  EXPECT_FALSE(next_attempted);
  EXPECT_FALSE(fs::exists(first));
  EXPECT_FALSE(fs::exists(next));
}

TEST(PatchPublication, RollbackConflictPreservesCancellationStatus) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "destination", late = dir.root / "later";
  files.atomic_write(src, "original\n", true);
  ControlledPatchOps ops;
  Cancellation cancel;
  ops.before = [&](const auto &op, const auto &path) {
    if (op == "sync" && path == dir.root && fs::exists(dst) && !fs::exists(src)) {
      EXPECT_EQ(files.read(dst), "edited\n");
      files.atomic_write(src, "independent\n");
      cancel.requested = true;
    }
  };
  try {
    publish_native_patch({move_file(src, dst), {{}, late, {}, "later"}}, cancel, ops);
    FAIL() << "expected cancellation";
  } catch (const Error &error) {
    EXPECT_TRUE(cancel.requested);
    EXPECT_EQ(error.code, 130);
    const std::string message = error.what();
    EXPECT_NE(message.find("Patch rollback needs attention"), std::string::npos) << message;
    EXPECT_NE(message.find("before-image: "), std::string::npos) << message;
  }
  EXPECT_EQ(files.read(src), "independent\n");
  EXPECT_EQ(files.read(dst), "edited\n");
  EXPECT_FALSE(fs::exists(late));
}

TEST(PatchPublication, FailedPublicationOrSourceRetirementPreservesSourceAndMode) {
  for (const auto &point : {"parent", "child", "link", "sync", "remove", "metadata"}) {
    SCOPED_TRACE(point);
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto src = dir.root / "source", dst = dir.root / "new/deep/destination";
    files.atomic_write(src, "original\n", true);
    bool fired = false;
    ops.before = [&](const auto &op, const auto &path) {
      if (std::string(point) == "remove" && op == "remove" && path == src) {
        EXPECT_EQ(permissions(dst), 0600);
      }
      if (!fired && ((std::string(point) == "parent" && op == "sync" && path == dir.root &&
                      fs::exists(dir.root / "new")) ||
                     (std::string(point) == "child" && op == "sync" && path == dir.root / "new") ||
                     (std::string(point) == "link" && op == "link" && path == dst) ||
                     (std::string(point) == "sync" && op == "sync" && path == dst.parent_path()) ||
                     (std::string(point) == "remove" && op == "remove" && path == src) ||
                     (std::string(point) == "metadata" && op == "metadata"))) {
        fired = true;
        throw Error("injected patch I/O failure");
      }
    };
    EXPECT_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops), Error);
    EXPECT_TRUE(fired);
    EXPECT_EQ(files.read(src), "original\n");
    EXPECT_EQ(permissions(src), 0600);
    EXPECT_FALSE(fs::exists(dst));
  }
}
TEST(PatchPublication, ReplacementDuringRetirementPreservesBothWriters) {
  for (std::string point : {"replace-source", "replace-destination", "replace-during-rollback"}) {
    SCOPED_TRACE(point);
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto src = dir.root / "source", dst = dir.root / "destination", late = dir.root / "later";
    files.atomic_write(src, "original\n", true);
    bool replaced = false;
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "remove" && path == src && point != "replace-during-rollback") {
        files.atomic_write(point == "replace-source" ? src : dst, "other writer\n");
        replaced = true;
      }
      if (point == "replace-during-rollback") {
        if (op == "link" && path == late)
          throw Error("later patch failure");
        if (op == "remove" && path == dst) {
          files.atomic_write(dst, "other writer\n");
          replaced = true;
        }
      }
    };
    EXPECT_THROW(
        publish_native_patch({move_file(src, dst), {{}, late, {}, "later"}}, Cancellation{}, ops),
        Error);
    EXPECT_TRUE(replaced);
    EXPECT_EQ(files.read(src), point == "replace-source" ? "other writer\n" : "original\n");
    EXPECT_EQ(files.read(dst), point == "replace-source" ? "edited\n" : "other writer\n");
    EXPECT_FALSE(fs::exists(late));
  }
}
TEST(PatchPublication, LosingRestoredSourceDuringCleanupRetainsEditedDestination) {
  for (std::string race : {"remove-source", "replace-source", "occupy-destination"}) {
    SCOPED_TRACE(race);
    TempDirectory outer;
    const auto parent = outer.root / "temporary: work";
    ASSERT_TRUE(fs::create_directory(parent));
    TempDirectory dir(parent);
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto src = dir.root / "source", dst = dir.root / "destination", late = dir.root / "late";
    files.atomic_write(src, "original\n", true);
    bool cleaning = false;
    ops.before = [&](const auto &operation, const auto &path) {
      if (operation == "link" && path == late)
        throw Error("later patch failure");
      if (operation == "remove" && path == dst) {
        EXPECT_EQ(files.read(src), "original\n");
        if (race == "replace-source")
          files.atomic_write(src, "independent source\n");
        else
          files.remove(src);
        cleaning = true;
      }
      if (operation == "sync" && cleaning && race == "occupy-destination" && !fs::exists(dst))
        files.atomic_write(dst, "independent destination\n");
    };
    try {
      publish_native_patch({move_file(src, dst), {{}, late, {}, "later"}}, Cancellation{}, ops);
      FAIL() << "expected patch failure";
    } catch (const Error &error) {
      ASSERT_TRUE(cleaning);
      EXPECT_FALSE(fs::exists(late));
      if (race == "replace-source")
        EXPECT_EQ(files.read(src), "independent source\n");
      else
        EXPECT_FALSE(fs::exists(src));
      if (race == "occupy-destination") {
        EXPECT_EQ(files.read(dst), "independent destination\n");
        const std::string message = error.what();
        ASSERT_FALSE(ops.last_capture.empty());
        EXPECT_NE(message.find("; retained at " + ops.last_capture.string() + ": "),
                  std::string::npos)
            << message;
        EXPECT_EQ(files.read(ops.last_capture), "edited\n");
        EXPECT_EQ(permissions(ops.last_capture), 0600);
      } else {
        EXPECT_EQ(files.read(dst), "edited\n");
        EXPECT_EQ(permissions(dst), 0600);
      }
    }
  }
}
TEST(PatchPublication, RollbackRestoresSourceBeforeRetiringOwnedDestination) {
  for (const auto &point :
       {"clean", "intervening-source", "intervening-destination", "failed-restore"}) {
    SCOPED_TRACE(point);
    TempDirectory dir;
    NativeFileSystem files;
    ControlledPatchOps ops;
    const auto src = dir.root / "source", dst = dir.root / "destination", late = dir.root / "later";
    files.atomic_write(src, "original\n", true);
    bool failed_late = false, retired_destination = false;
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "link" && path == late) {
        EXPECT_FALSE(fs::exists(src));
        EXPECT_EQ(files.read(dst), "edited\n");
        failed_late = true;
        if (std::string(point) == "intervening-source")
          files.atomic_write(src, "other\n");
        if (std::string(point) == "intervening-destination")
          files.atomic_write(dst, "other\n");
        throw Error("later patch failure");
      }
      if (op == "link" && path == src && std::string(point) == "failed-restore")
        throw Error("cannot restore");
      if (op == "remove" && path == dst) {
        EXPECT_EQ(files.read(src), "original\n");
        retired_destination = true;
      }
    };
    try {
      publish_native_patch({move_file(src, dst), {{}, late, {}, "later"}}, Cancellation{}, ops);
      FAIL() << "expected patch failure";
    } catch (const Error &error) {
      if (std::string(point) != "clean") {
        const std::string message = error.what(), prefix = "(before-image: ";
        const auto offset = message.find(prefix);
        ASSERT_NE(offset, std::string::npos) << message;
        ASSERT_EQ(message.back(), ')');
        const auto saved =
            message.substr(offset + prefix.size(), message.size() - offset - prefix.size() - 1);
        EXPECT_EQ(files.read(saved), "original\n");
        EXPECT_EQ(permissions(saved), 0600);
      }
    }
    EXPECT_TRUE(failed_late);
    EXPECT_EQ(retired_destination, std::string(point) == "clean");
    EXPECT_FALSE(fs::exists(late));
    if (std::string(point) == "failed-restore") {
      EXPECT_FALSE(fs::exists(src));
      EXPECT_EQ(files.read(dst), "edited\n");
    } else if (std::string(point) == "intervening-source") {
      EXPECT_EQ(files.read(src), "other\n");
      EXPECT_EQ(files.read(dst), "edited\n");
    } else {
      EXPECT_EQ(files.read(src), "original\n");
      EXPECT_EQ(permissions(src), 0600);
      if (std::string(point) == "clean")
        EXPECT_FALSE(fs::exists(dst));
      else
        EXPECT_EQ(files.read(dst), "other\n");
    }
  }
}

#ifdef __APPLE__
TEST(PatchPublication, UnsupportedMacFileFlagsLeaveOriginalIntact) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "moved";
  files.atomic_write(src, "original\n");
  ASSERT_EQ(::chflags(src.c_str(), UF_NODUMP), 0);
  EXPECT_THROW(files.publish_patch({move_file(src, dst)}, Cancellation{}), Error);
  EXPECT_EQ(files.read(src), "original\n");
  struct stat status {};
  ASSERT_EQ(::stat(src.c_str(), &status), 0);
  EXPECT_NE(status.st_flags & UF_NODUMP, 0u);
  EXPECT_FALSE(fs::exists(dst));
}
TEST(PatchPublication, MacFlagsSetWhileAcquiringBeforeImagePreserveSource) {
  TempDirectory dir;
  NativeFileSystem files;
  ControlledPatchOps ops;
  const auto src = dir.root / "source", dst = dir.root / "moved";
  files.atomic_write(src, "original\n");
  bool flagged = false;
  ops.before = [&](const auto &operation, const auto &) {
    if (operation == "link" && !flagged) {
      ASSERT_EQ(::chflags(src.c_str(), UF_NODUMP), 0);
      flagged = true;
    }
  };
  EXPECT_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops), Error);
  EXPECT_TRUE(flagged);
  EXPECT_EQ(files.read(src), "original\n");
  struct stat status {};
  ASSERT_EQ(::stat(src.c_str(), &status), 0);
  EXPECT_NE(status.st_flags & UF_NODUMP, 0u);
  EXPECT_FALSE(fs::exists(dst));
}
constexpr char test_attribute[] = "com.example.codet.patch";
const std::string binary_value("hello\0world", 11);

std::string read_attribute(const fs::path &path) {
  std::string value(binary_value.size(), '\0');
  if (::getxattr(path.c_str(), test_attribute, value.data(), value.size(), 0, 0) !=
      static_cast<ssize_t>(value.size()))
    throw Error("Missing test attribute");
  return value;
}
std::string file_acl(const fs::path &path);
void set_test_acl(const fs::path &path);

TEST(PatchPublication, MacAttributesAndResourceForkSurviveUpdatesMovesAndRollback) {
  // Include non-text bytes and force the resource-fork verifier to cross a block boundary.
  const std::string fork = std::string(65539, 'q') + binary_value;
  for (std::string action : {"update", "move", "rollback"}) {
    SCOPED_TRACE(action);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", other = dir.root / "moved", late = dir.root / "late";
    const auto dst = action == "update" ? src : other;
    files.atomic_write(src, "original\n");
    ASSERT_EQ(
        ::setxattr(src.c_str(), test_attribute, binary_value.data(), binary_value.size(), 0, 0), 0);
    {
      std::ofstream output(src / "..namedfork/rsrc", std::ios::binary);
      output << fork;
      output.close();
      ASSERT_TRUE(output);
    }
    ASSERT_NO_FATAL_FAILURE(set_test_acl(src));
    ASSERT_EQ(::chmod(src.c_str(), 0444), 0);
    const auto acl = file_acl(src);
    ControlledPatchOps ops;
    const auto change = move_file(src, dst);
    if (action == "rollback") {
      bool moved = false;
      ops.before = [&](const auto &op, const auto &path) {
        if (op == "link" && path == late) {
          EXPECT_FALSE(fs::exists(src));
          EXPECT_EQ(files.read(dst), "edited\n");
          EXPECT_EQ(read_attribute(dst), binary_value);
          EXPECT_EQ(files.read(dst / "..namedfork/rsrc"), fork);
          moved = true;
          throw Error("later patch failure");
        }
      };
      EXPECT_THROW(publish_native_patch({change, {{}, late, {}, "later"}}, Cancellation{}, ops),
                   Error);
      EXPECT_TRUE(moved);
      EXPECT_FALSE(fs::exists(dst));
    } else {
      ASSERT_NO_THROW(publish_native_patch({change}, Cancellation{}, ops));
    }
    const auto &result = action == "rollback" ? src : dst;
    EXPECT_EQ(files.read(result), action == "rollback" ? "original\n" : "edited\n");
    EXPECT_EQ(read_attribute(result), binary_value);
    EXPECT_EQ(files.read(result / "..namedfork/rsrc"), fork);
    EXPECT_EQ(permissions(result), 0444);
    EXPECT_EQ(file_acl(result), acl);
  }
}
struct CorruptStagedAttribute : PatchFileOps {
  mutable bool corrupted = false;
  void preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged,
                         int staged_fd, const Cancellation &cancel) const override {
    PatchFileOps::preserve_metadata(source, source_fd, staged, staged_fd, cancel);
    ASSERT_EQ(::fsetxattr(staged_fd, test_attribute, "other", 5, 0, 0), 0);
    corrupted = true;
  }
};
TEST(PatchPublication, MetadataVerificationFailurePreservesOriginal) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "moved";
  files.atomic_write(src, "original\n", true);
  ASSERT_EQ(::setxattr(src.c_str(), test_attribute, binary_value.data(), binary_value.size(), 0, 0),
            0);
  CorruptStagedAttribute ops;
  try {
    publish_native_patch({move_file(src, dst)}, Cancellation{}, ops);
    FAIL() << "published a corrupted staged attribute";
  } catch (const Error &error) {
    EXPECT_NE(std::string(error.what()).find("Cannot verify staged patch metadata"),
              std::string::npos);
  }
  EXPECT_TRUE(ops.corrupted);
  EXPECT_EQ(files.read(src), "original\n");
  EXPECT_EQ(permissions(src), 0600);
  EXPECT_EQ(read_attribute(src), binary_value);
  EXPECT_FALSE(fs::exists(dst));
}

std::string file_acl(const fs::path &path) {
  const auto acl = ::acl_get_file(path.c_str(), ACL_TYPE_EXTENDED);
  if (!acl)
    throw Error("Cannot read test ACL");
  std::unique_ptr<void, decltype(&::acl_free)> acl_owner(acl, ::acl_free);
  ssize_t len = 0;
  const auto text = ::acl_to_text(acl, &len);
  if (!text || len < 0)
    throw Error("Cannot serialize test ACL");
  std::unique_ptr<void, decltype(&::acl_free)> text_owner(text, ::acl_free);
  return {text, static_cast<size_t>(len)};
}
void set_test_acl(const fs::path &path) {
  acl_t acl = ::acl_init(1);
  ASSERT_NE(acl, nullptr);
  acl_entry_t entry;
  ASSERT_EQ(::acl_create_entry(&acl, &entry), 0);
  std::unique_ptr<void, decltype(&::acl_free)> acl_owner(acl, ::acl_free);
  // Darwin's well-known group UUID for everyone (gid 12).
  unsigned char everyone[16] = {0xab, 0xcd, 0xef, 0xab, 0xcd, 0xef, 0xab, 0xcd,
                                0xef, 0xab, 0xcd, 0xef, 0,    0,    0,    12};
  ASSERT_EQ(::acl_set_tag_type(entry, ACL_EXTENDED_ALLOW), 0);
  ASSERT_EQ(::acl_set_qualifier(entry, everyone), 0);
  acl_permset_t permissions;
  ASSERT_EQ(::acl_get_permset(entry, &permissions), 0);
  ASSERT_EQ(::acl_add_perm(permissions, ACL_READ_ATTRIBUTES), 0);
  ASSERT_EQ(::acl_set_file(path.c_str(), ACL_TYPE_EXTENDED, acl), 0);
}
TEST(PatchPublication, MacExtendedAclSurvivesEditedMove) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "moved";
  files.atomic_write(src, "original\n", true);
  ASSERT_NO_FATAL_FAILURE(set_test_acl(src));
  const auto expected = file_acl(src);
  ASSERT_FALSE(expected.empty());
  ASSERT_NO_THROW(files.publish_patch({move_file(src, dst)}, Cancellation{}));
  EXPECT_EQ(file_acl(dst), expected);
}

TEST(PatchPublication, MacMetadataEditedAtCaptureSurvives) {
  for (std::string kind : {"attribute", "resource fork", "ACL"}) {
    SCOPED_TRACE(kind);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source";
    files.atomic_write(src, "original\n");
    const auto fork = src / "..namedfork/rsrc";
    const std::string original(65539, 'a'), edited(65539, 'b');
    if (kind == "resource fork") {
      std::ofstream out(fork, std::ios::binary);
      out << original;
      out.close();
      ASSERT_TRUE(out);
    }
    bool changed = false;
    std::string edited_acl;
    ControlledPatchOps ops;
    ops.before = [&](const auto &op, const auto &path) {
      if (op != "remove" || path != src)
        return;
      if (kind == "attribute") {
        ASSERT_EQ(
            ::setxattr(src.c_str(), test_attribute, binary_value.data(), binary_value.size(), 0, 0),
            0);
      } else if (kind == "resource fork") {
        std::ofstream out(fork, std::ios::binary);
        out << edited;
        out.close();
        ASSERT_TRUE(out);
      } else {
        ASSERT_NO_FATAL_FAILURE(set_test_acl(src));
        edited_acl = file_acl(src);
        ASSERT_FALSE(edited_acl.empty());
      }
      changed = true;
    };
    EXPECT_THROW(publish_native_patch({move_file(src, src)}, Cancellation{}, ops), Error);
    ASSERT_TRUE(changed);
    EXPECT_EQ(files.read(src), "original\n");
    if (kind == "attribute")
      EXPECT_EQ(read_attribute(src), binary_value);
    else if (kind == "resource fork")
      EXPECT_EQ(files.read(fork), edited);
    else
      EXPECT_EQ(file_acl(src), edited_acl);
  }
}
TEST(PatchPublication, MacAttributeEditedAtRollbackCaptureSurvives) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", late = dir.root / "late";
  files.atomic_write(src, "original\n");
  bool rolling_back = false, changed = false;
  ControlledPatchOps ops;
  ops.before = [&](const auto &op, const auto &path) {
    if (op == "link" && path == late) {
      EXPECT_EQ(files.read(src), "edited\n");
      rolling_back = true;
      throw Error("later patch failure");
    }
    if (rolling_back && op == "remove" && path == src) {
      ASSERT_EQ(
          ::setxattr(src.c_str(), test_attribute, binary_value.data(), binary_value.size(), 0, 0),
          0);
      changed = true;
    }
  };
  try {
    publish_native_patch({move_file(src, src), {{}, late, {}, "later"}}, Cancellation{}, ops);
    FAIL() << "expected rollback conflict";
  } catch (const Error &error) {
    EXPECT_NE(std::string(error.what()).find("before-image: "), std::string::npos);
  }
  ASSERT_TRUE(changed);
  EXPECT_EQ(files.read(src), "edited\n");
  EXPECT_EQ(read_attribute(src), binary_value);
}
#elif defined(__linux__)
// Linux's ACL xattr ABI uses little-endian fields, independent of the host byte order.
std::string named_acl(uint32_t user_id) {
  const posix_acl_xattr_header header{htole32(POSIX_ACL_XATTR_VERSION)};
  std::string bytes(reinterpret_cast<const char *>(&header), sizeof(header));
  const auto add = [&](uint16_t tag, uint16_t permissions, uint32_t id = UINT32_MAX) {
    const posix_acl_xattr_entry entry{htole16(tag), htole16(permissions), htole32(id)};
    bytes.append(reinterpret_cast<const char *>(&entry), sizeof(entry));
  };
  // The same ACL is used as a directory default. Let its owner traverse staged directories.
  add(ACL_USER_OBJ, 7);
  add(ACL_USER, 4, user_id);
  add(ACL_GROUP_OBJ, 0);
  add(ACL_MASK, 4);
  add(ACL_OTHER, 0);
  return bytes;
}
constexpr char linux_access_acl[] = "system.posix_acl_access";
constexpr char linux_default_acl[] = "system.posix_acl_default";
std::optional<std::string> read_test_acl(const fs::path &path) {
  std::array<char, 1024> acl{};
  const auto n = ::getxattr(path.c_str(), linux_access_acl, acl.data(), acl.size());
  if (n < 0) {
    if (errno == ENODATA)
      return std::nullopt;
    throw Error("Cannot read test ACL: " + path.string());
  }
  return std::string(acl.data(), static_cast<size_t>(n));
}
TEST(PatchPublication, LinuxEditsPreserveNamedAccessAclAndRemoveInheritedEntries) {
  const std::string acl = named_acl(45678);
  for (std::string kind : {"named", "inherited", "ordinary"}) {
    SCOPED_TRACE(kind);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", dst = dir.root / "directory" / "destination";
    files.atomic_write(src, "original\n");
    fs::create_directory(dst.parent_path());
    if (kind != "ordinary") {
      const auto path = kind == "named" ? src : dst.parent_path();
      const auto name = kind == "named" ? linux_access_acl : linux_default_acl;
      const int rc = ::setxattr(path.c_str(), name, acl.data(), acl.size(), 0);
      if (rc && errno == EOPNOTSUPP)
        GTEST_SKIP() << "test filesystem does not support POSIX ACLs";
      ASSERT_EQ(rc, 0);
    }
    const auto expected = read_test_acl(src);
    ASSERT_EQ(expected, kind == "named" ? std::optional<std::string>{acl} : std::nullopt);
    const auto mode = permissions(src);
    bool prepared = false;
    ControlledPatchOps ops;
    ops.before = [&](const auto &op, const auto &path) {
      if (op == "metadata") {
        EXPECT_EQ(read_test_acl(path).has_value(), kind == "inherited");
        prepared = true;
      }
    };
    ASSERT_NO_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops));
    EXPECT_TRUE(prepared);
    EXPECT_EQ(files.read(dst), "edited\n");
    EXPECT_EQ(permissions(dst), mode);
    EXPECT_EQ(read_test_acl(dst), expected);
  }
}
TEST(PatchPublication, LinuxAccessAclChangeAtCaptureSurvives) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source";
  files.atomic_write(src, "original\n");
  const auto original = named_acl(45678), edited = named_acl(45679);
  const int rc = ::setxattr(src.c_str(), linux_access_acl, original.data(), original.size(), 0);
  if (rc && errno == EOPNOTSUPP)
    GTEST_SKIP() << "test filesystem does not support POSIX ACLs";
  ASSERT_EQ(rc, 0);
  const auto mode = permissions(src);
  bool changed = false;
  ControlledPatchOps ops;
  ops.before = [&](const auto &op, const auto &path) {
    if (op == "remove" && path == src) {
      ASSERT_EQ(::setxattr(src.c_str(), linux_access_acl, edited.data(), edited.size(), 0), 0);
      EXPECT_EQ(permissions(src), mode);
      changed = true;
    }
  };
  EXPECT_THROW(publish_native_patch({move_file(src, src)}, Cancellation{}, ops), Error);
  ASSERT_TRUE(changed);
  EXPECT_EQ(read_test_acl(src), edited);
  EXPECT_EQ(files.read(src), "original\n");
}

constexpr char user_binary[] = "user.codet.binary";
constexpr char user_empty[] = "user.codet.empty";
constexpr char user_annotation[] = "user.codet.annotation";

std::optional<std::string> linux_test_attribute(const fs::path &file, const char *name) {
  const auto size = ::getxattr(file.c_str(), name, nullptr, 0);
  if (size < 0) {
    if (errno == ENODATA)
      return std::nullopt;
    throw Error("Cannot inspect test attribute " + std::string(name) + " on " + file.string());
  }
  std::string bytes(static_cast<size_t>(size), '\0');
  if (::getxattr(file.c_str(), name, bytes.data(), bytes.size()) != size)
    throw Error("Cannot read test attribute " + std::string(name) + " on " + file.string());
  return bytes;
}

std::pair<dev_t, ino_t> linux_test_identity(const fs::path &path) {
  struct stat status {};
  if (::lstat(path.c_str(), &status))
    throw Error("Missing test file: " + path.string());
  return {status.st_dev, status.st_ino};
}

struct EffectiveLabelOps : ControlledPatchOps {
  std::function<std::optional<std::string>(const fs::path &)> effective_label;
  std::optional<std::string> read_selinux_label(int, const fs::path &path) const override {
    return effective_label(path);
  }
};

TEST(PatchPublication, LinuxMoveComparesEffectiveLabelsIndependentlyOfListedAttributes) {
  using Label = std::optional<std::string>;
  const Label absent, first = "source_context", second = "other_context";
  for (const auto &labels : std::vector<std::pair<Label, Label>>{
           {first, first}, {first, second}, {absent, first}, {first, absent}, {absent, absent}}) {
    const auto &source_label = labels.first, &stage_label = labels.second;
    SCOPED_TRACE(::testing::Message()
                 << source_label.value_or("absent") << " to " << stage_label.value_or("absent"));
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", dst = dir.root / "moved";
    files.atomic_write(src, "original\n");
    const auto original = linux_test_identity(src);
    EffectiveLabelOps ops;
    bool read_source = false, read_stage = false, published = false, retired = false;
    // No labels are written into the file's xattr list. The reader models the kernel's
    // effective security context, including a label present on just one of the two mounts.
    ops.effective_label = [&](const fs::path &path) {
      if (linux_test_identity(path) == original) {
        read_source = true;
        return source_label;
      }
      read_stage = true;
      return stage_label;
    };
    ops.after_link = [&](const auto &path) { published |= path == dst; };
    ops.after_retire = [&](const auto &path) { retired |= path == src; };
    if (source_label == stage_label) {
      ASSERT_NO_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops));
      EXPECT_TRUE(published);
      EXPECT_TRUE(retired);
      EXPECT_EQ(files.read(dst), "edited\n");
    } else {
      EXPECT_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops), Error);
      EXPECT_FALSE(published);
      EXPECT_FALSE(retired);
      EXPECT_FALSE(fs::exists(dst));
      EXPECT_EQ(linux_test_identity(src), original);
      EXPECT_EQ(files.read(src), "original\n");
    }
    EXPECT_TRUE(read_source);
    EXPECT_TRUE(read_stage);
  }
}

TEST(PatchPublication, LinuxAddRollbackPreservesAFileWhoseEffectiveLabelChanged) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto dst = dir.root / "added", late = dir.root / "late";
  EffectiveLabelOps ops;
  bool relabeled = false;
  ops.effective_label = [&](const auto &path) {
    return path == dst && relabeled ? "new_context" : "original_context";
  };
  ops.before = [&](const auto &operation, const auto &path) {
    if (operation == "link" && path == late) {
      relabeled = true;
      throw Error("later injected failure");
    }
  };
  const std::vector<PatchChange> changes{{{}, dst, {}, "edited\n"}, {{}, late, {}, "later\n"}};
  EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), IncompletePatchRollback);
  EXPECT_TRUE(relabeled);
  EXPECT_EQ(files.read(dst), "edited\n");
  EXPECT_FALSE(fs::exists(late));
}

class LinuxPatchAttributes : public ::testing::Test {
protected:
  TempDirectory dir;
  NativeFileSystem files;
  const std::string binary{"a\0b\xff", 4};

  void SetUp() override {
    const auto probe = dir.root / "probe";
    files.atomic_write(probe, "");
    const int rc = ::setxattr(probe.c_str(), user_empty, "", 0, 0);
    if (rc && errno == EOPNOTSUPP)
      GTEST_SKIP() << "test filesystem does not support user extended attributes";
    ASSERT_EQ(rc, 0);
  }
};

TEST_F(LinuxPatchAttributes, UpdateAndMovePreserveBinaryAndEmptyValuesAndRestoreTheOriginalInode) {
  for (bool move : {false, true}) {
    for (mode_t mode : {0444u, 0644u}) {
      for (bool rollback : {false, true}) {
        SCOPED_TRACE(::testing::Message()
                     << "move=" << move << ", mode=" << mode << ", rollback=" << rollback);
        TempDirectory batch(dir.root);
        const auto src = batch.root / "source", dst = move ? batch.root / "moved" : src;
        const auto late = batch.root / "late";
        files.atomic_write(src, "original\n");
        ASSERT_EQ(::setxattr(src.c_str(), user_binary, binary.data(), binary.size(), 0), 0);
        ASSERT_EQ(::setxattr(src.c_str(), user_empty, "", 0, 0), 0);
        ASSERT_EQ(::chmod(src.c_str(), mode), 0);
        const auto original = linux_test_identity(src);
        const auto verify_edited = [&] {
          EXPECT_EQ(files.read(dst), "edited\n");
          EXPECT_EQ(permissions(dst), mode);
          EXPECT_NE(linux_test_identity(dst), original);
          EXPECT_EQ(linux_test_attribute(dst, user_binary), binary);
          EXPECT_EQ(linux_test_attribute(dst, user_empty), std::string{});
          if (move) {
            EXPECT_FALSE(fs::exists(src));
          }
        };
        std::vector<PatchChange> changes{move_file(src, dst)};
        ControlledPatchOps ops;
        if (rollback) {
          changes.push_back({{}, late, {}, "later"});
          bool failed_late = false;
          ops.before = [&](const auto &op, const auto &path) {
            if (op == "link" && path == late) {
              verify_edited();
              failed_late = true;
              throw Error("later injected failure");
            }
          };
          EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
          ASSERT_TRUE(failed_late);
          EXPECT_EQ(linux_test_identity(src), original);
          EXPECT_EQ(files.read(src), "original\n");
          EXPECT_EQ(permissions(src), mode);
          EXPECT_EQ(linux_test_attribute(src, user_binary), binary);
          EXPECT_EQ(linux_test_attribute(src, user_empty), std::string{});
          if (move) {
            EXPECT_FALSE(fs::exists(dst));
          }
        } else {
          ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
          verify_edited();
        }
      }
    }
  }
}

TEST_F(LinuxPatchAttributes, ConcurrentChangeToAnExistingUserAttributeSurvivesCapture) {
  const auto src = dir.root / "source";
  files.atomic_write(src, "original\n");
  const auto original = linux_test_identity(src);
  ASSERT_EQ(::setxattr(src.c_str(), user_binary, binary.data(), binary.size(), 0), 0);
  std::string writer = binary;
  writer.front() = 'w';
  bool changed = false;
  ControlledPatchOps ops;
  ops.before_retire = [&](const auto &path, const auto &) {
    if (path == src) {
      ASSERT_EQ(::setxattr(src.c_str(), user_binary, writer.data(), writer.size(), 0), 0);
      changed = true;
    }
  };
  EXPECT_THROW(publish_native_patch({move_file(src, src)}, Cancellation{}, ops), Error);
  ASSERT_TRUE(changed);
  EXPECT_EQ(linux_test_identity(src), original);
  EXPECT_EQ(files.read(src), "original\n");
  EXPECT_EQ(linux_test_attribute(src, user_binary), writer);
}

TEST_F(LinuxPatchAttributes, UnwritableDestinationAttributeAbortsBeforePublication) {
  const auto src = dir.root / "source", dst = dir.root / "destination";
  files.atomic_write(src, "original\n");
  ASSERT_EQ(::setxattr(src.c_str(), user_binary, binary.data(), binary.size(), 0), 0);
  const auto original = linux_test_identity(src);
  struct RejectWrites : PatchFileOps {
    int destination_fd = -1;
    void preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged, int,
                           const Cancellation &cancel) const override {
      PatchFileOps::preserve_metadata(source, source_fd, staged, destination_fd, cancel);
    }
  } ops;
  // Linux rejects user xattrs on pipes. Use its real fsetxattr failure at the
  // copy boundary while the publisher owns an ordinary private staged file.
  int fds[2];
  ASSERT_EQ(::pipe(fds), 0);
  ops.destination_fd = fds[1];
  try {
    publish_native_patch({move_file(src, dst)}, Cancellation{}, ops);
    ADD_FAILURE() << "Published despite an attribute write failure";
  } catch (const Error &error) {
    EXPECT_NE(std::string(error.what()).find("Cannot copy " + std::string(user_binary)),
              std::string::npos)
        << error.what();
    EXPECT_NE(std::string(error.what()).find(src.string()), std::string::npos);
  }
  ::close(fds[0]);
  ::close(fds[1]);
  EXPECT_EQ(linux_test_identity(src), original);
  EXPECT_EQ(linux_test_attribute(src, user_binary), binary);
  EXPECT_EQ(files.read(src), "original\n");
  EXPECT_FALSE(fs::exists(dst));
}

TEST_F(LinuxPatchAttributes, CorruptedStagedUserAttributeFailsBeforePublication) {
  const auto src = dir.root / "source", dst = dir.root / "destination";
  files.atomic_write(src, "original\n");
  const auto original = linux_test_identity(src);
  ASSERT_EQ(::setxattr(src.c_str(), user_binary, binary.data(), binary.size(), 0), 0);
  struct Corrupt : ControlledPatchOps {
    mutable bool corrupted = false;
    void preserve_metadata(const fs::path &source, int source_fd, const fs::path &staged,
                           int staged_fd, const Cancellation &cancel) const override {
      PatchFileOps::preserve_metadata(source, source_fd, staged, staged_fd, cancel);
      // XATTR_REPLACE requires the native copier to have actually installed the attribute.
      ASSERT_EQ(::fsetxattr(staged_fd, user_binary, "oops", 4, XATTR_REPLACE), 0);
      corrupted = true;
    }
  } ops;
  bool linked = false;
  ops.after_link = [&](const auto &path) { linked |= path == dst; };
  EXPECT_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops), Error);
  ASSERT_TRUE(ops.corrupted);
  EXPECT_FALSE(linked);
  EXPECT_FALSE(fs::exists(dst));
  EXPECT_EQ(linux_test_identity(src), original);
  EXPECT_EQ(files.read(src), "original\n");
  EXPECT_EQ(linux_test_attribute(src, user_binary), binary);
}

TEST_F(LinuxPatchAttributes, NewAnnotationSurvivesForwardAddOrUpdateAndAFailedBatch) {
  for (bool add : {false, true}) {
    for (bool rollback : {false, true}) {
      SCOPED_TRACE(::testing::Message() << "add=" << add << ", rollback=" << rollback);
      TempDirectory batch(dir.root);
      const auto dst = batch.root / "item", late = batch.root / "late";
      if (!add)
        files.atomic_write(dst, "original\n");
      const auto change = add ? PatchChange{{}, dst, {}, "edited\n"} : move_file(dst, dst);
      std::vector<PatchChange> changes{change};
      ControlledPatchOps ops;
      bool annotated = false, failed_late = false, displaced = false;
      ops.after_link = [&](const auto &path) {
        if (path == dst && !annotated) {
          ASSERT_EQ(
              ::setxattr(dst.c_str(), user_annotation, binary.data(), binary.size(), XATTR_CREATE),
              0);
          annotated = true;
        }
      };
      ops.before_retire = [&](const auto &path, const auto &) {
        displaced |= annotated && path == dst;
      };
      if (rollback) {
        changes.push_back({{}, late, {}, "later"});
        ops.before = [&](const auto &op, const auto &path) {
          if (op == "link" && path == late) {
            EXPECT_EQ(files.read(dst), "edited\n");
            EXPECT_EQ(linux_test_attribute(dst, user_annotation), binary);
            failed_late = true;
            throw Error("later injected failure");
          }
        };
        EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), IncompletePatchRollback);
        EXPECT_TRUE(failed_late);
      } else {
        ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
      }
      EXPECT_TRUE(annotated);
      EXPECT_FALSE(displaced);
      EXPECT_EQ(files.read(dst), "edited\n");
      EXPECT_EQ(linux_test_attribute(dst, user_annotation), binary);
    }
  }
}

TEST_F(LinuxPatchAttributes, AnnotationOnPublishedMoveLeavesTheSourceInPlace) {
  const auto src = dir.root / "source", dst = dir.root / "destination";
  files.atomic_write(src, "original\n");
  const auto original = linux_test_identity(src);
  ControlledPatchOps ops;
  bool annotated = false, retired_source = false;
  ops.after_link = [&](const auto &path) {
    if (path == dst && !annotated) {
      ASSERT_EQ(
          ::setxattr(dst.c_str(), user_annotation, binary.data(), binary.size(), XATTR_CREATE), 0);
      annotated = true;
    }
  };
  ops.before_retire = [&](const auto &path, const auto &) { retired_source |= path == src; };
  EXPECT_THROW(publish_native_patch({move_file(src, dst)}, Cancellation{}, ops), Error);
  ASSERT_TRUE(annotated);
  EXPECT_FALSE(retired_source);
  EXPECT_EQ(linux_test_identity(src), original);
  EXPECT_EQ(files.read(src), "original\n");
  EXPECT_EQ(files.read(dst), "edited\n");
  EXPECT_EQ(linux_test_attribute(dst, user_annotation), binary);
}

TEST(PatchPublication, LinuxRefusesToEditAFileWithCapabilityMetadata) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "moved";
  files.atomic_write(src, "original\n", true);
  ASSERT_EQ(permissions(src) & 0111, 0);
  // Linux VFS capability xattr revision 2, both capability sets and all flags zero.
  // A non-executable text fixture needs only the presence of this attribute.
  std::array<unsigned char, 20> inert{};
  inert[3] = 2;
  constexpr char capability[] = "security.capability";
  const int rc = ::setxattr(src.c_str(), capability, inert.data(), inert.size(), 0);
  if (rc && (errno == EPERM || errno == EACCES || errno == EOPNOTSUPP))
    GTEST_SKIP() << "test requires file capability xattrs and permission to set one";
  ASSERT_EQ(rc, 0);
  const auto original = linux_test_identity(src);
  const auto expected = linux_test_attribute(src, capability);
  ASSERT_TRUE(expected.has_value());
  for (const auto &target : {src, dst}) {
    ControlledPatchOps ops;
    bool published = false, retired = false;
    ops.after_link = [&](const auto &path) { published |= path == target; };
    ops.before_retire = [&](const auto &, const auto &) { retired = true; };
    try {
      publish_native_patch({move_file(src, target)}, Cancellation{}, ops);
      FAIL() << "edited a capability-bearing file";
    } catch (const Error &error) {
      EXPECT_NE(std::string(error.what()).find(capability), std::string::npos);
      EXPECT_NE(std::string(error.what()).find(src.string()), std::string::npos);
    }
    EXPECT_FALSE(published);
    EXPECT_FALSE(retired);
    EXPECT_EQ(linux_test_identity(src), original);
    EXPECT_EQ(files.read(src), "original\n");
    EXPECT_EQ(linux_test_attribute(src, capability), expected);
    EXPECT_FALSE(fs::exists(dst));
  }
}
#endif
} // namespace
