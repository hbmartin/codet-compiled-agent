#include "codet/patch.hpp"
#include "codet/support.hpp"
#include "temp.hpp"
#include <algorithm>
#include <cerrno>
#include <fstream>
#include <gtest/gtest.h>
#include <sys/stat.h>
#include <system_error>
#ifdef __APPLE__
#include <sys/xattr.h>
#endif

using namespace codet;
namespace {
struct MetadataOps : PatchFileOps {
  std::function<void(const fs::path &)> before_link, after_link, before_retire;
  std::function<void(const fs::path &)> reading_acl;
  void link_exclusive(const fs::path &from, const fs::path &to) const override {
    if (before_link)
      before_link(to);
    PatchFileOps::link_exclusive(from, to);
    if (after_link)
      after_link(to);
  }
  void retire(const fs::path &from, const fs::path &to) const override {
    if (before_retire)
      before_retire(from);
    PatchFileOps::retire(from, to);
  }
  std::string read_acl(int fd, const fs::path &path) const override {
    if (reading_acl)
      reading_acl(path);
    return PatchFileOps::read_acl(fd, path);
  }
};

std::pair<dev_t, ino_t> identity(const fs::path &path) {
  struct stat st {};
  if (::lstat(path.c_str(), &st))
    throw Error("Missing test inode: " + path.string());
  return {st.st_dev, st.st_ino};
}

TEST(PatchMetadataPolicy, DeleteWithDeniedAclRemovesAndCanRestoreTheExactInode) {
  for (bool rollback : {false, true}) {
    SCOPED_TRACE(rollback);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", late = dir.root / "late";
    files.atomic_write(src, "before");
    const auto original = identity(src);
    std::vector<PatchChange> changes{{src, {}, digest("before"), {}}};
    MetadataOps ops;
    bool denied_source = false, denied_capture = false, failed_late = false;
    ops.reading_acl = [&](const fs::path &path) {
      if (identity(path) == original) {
        denied_source |= path == src;
        denied_capture |= path.filename() == "retired";
        throw std::system_error(EACCES, std::generic_category(), "injected ACL denial");
      }
    };
    if (rollback) {
      changes.push_back({{}, late, {}, "later"});
      ops.before_link = [&](const fs::path &path) {
        if (path == late) {
          EXPECT_FALSE(fs::exists(src));
          failed_late = true;
          throw Error("later injected failure");
        }
      };
      EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
      EXPECT_TRUE(failed_late);
      EXPECT_EQ(identity(src), original);
      EXPECT_EQ(files.read(src), "before");
    } else {
      ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
      EXPECT_FALSE(fs::exists(src));
    }
    EXPECT_TRUE(denied_source);
    EXPECT_TRUE(denied_capture);
  }
}

TEST(PatchMetadataPolicy, DeleteStillPropagatesIoErrorsAndCancellation) {
  for (bool cancel : {false, true}) {
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source";
    files.atomic_write(src, "before");
    MetadataOps ops;
    bool injected = false;
    ops.reading_acl = [&](const fs::path &) {
      injected = true;
      if (cancel)
        throw Error("Interrupted", 130);
      throw std::system_error(EIO, std::generic_category(), "injected ACL I/O error");
    };
    try {
      publish_native_patch({{src, {}, digest("before"), {}}}, Cancellation{}, ops);
      FAIL() << "unexpected deletion";
    } catch (const Error &error) {
      EXPECT_EQ(error.code, cancel ? 130 : 1);
      if (!cancel) {
        EXPECT_NE(std::string(error.what()).find("injected ACL I/O error"), std::string::npos);
      }
    }
    EXPECT_TRUE(injected);
    EXPECT_EQ(files.read(src), "before");
  }
}

TEST(PatchMetadataPolicy, DeleteKeepsTheFileIfItsPreviouslyReadableAclCannotBeVerified) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source";
  files.atomic_write(src, "before");
  const auto original = identity(src);
  MetadataOps ops;
  bool captured = false;
  ops.reading_acl = [&](const fs::path &path) {
    if (path.filename() == "retired") {
      captured = true;
      throw std::system_error(EACCES, std::generic_category(), "ACL read denied after rename");
    }
  };
  EXPECT_THROW(publish_native_patch({{src, {}, digest("before"), {}}}, Cancellation{}, ops), Error);
  EXPECT_TRUE(captured);
  EXPECT_EQ(identity(src), original);
  EXPECT_EQ(files.read(src), "before");
}

TEST(PatchMetadataPolicy, EditingAnAliasRequiresFullMetadataInEitherPreparationOrder) {
  for (bool delete_first : {false, true}) {
    for (bool deny : {false, true}) {
      SCOPED_TRACE(delete_first);
      SCOPED_TRACE(deny);
      TempDirectory dir;
      NativeFileSystem files;
      const auto src = dir.root / "source", alias = dir.root / "alias";
      files.atomic_write(src, "before");
      fs::create_hard_link(src, alias);
      const auto original = identity(src);
      std::vector<PatchChange> changes{{src, {}, digest("before"), {}},
                                       {alias, alias, digest("before"), "after"}};
      if (!delete_first)
        std::reverse(changes.begin(), changes.end());
      MetadataOps ops;
      bool retired = false, denied = false;
      ops.before_retire = [&](const fs::path &) { retired = true; };
      ops.reading_acl = [&](const fs::path &path) {
        if (deny && identity(path) == original) {
          denied = true;
          throw std::system_error(EPERM, std::generic_category(), "injected ACL denial");
        }
      };
      if (deny) {
        EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
        EXPECT_TRUE(denied);
        EXPECT_FALSE(retired);
        EXPECT_EQ(identity(src), original);
        EXPECT_EQ(identity(alias), original);
        EXPECT_EQ(files.read(alias), "before");
      } else {
        ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
        EXPECT_TRUE(retired);
        EXPECT_FALSE(fs::exists(src));
        EXPECT_EQ(files.read(alias), "after");
      }
    }
  }
}

#ifdef __APPLE__
constexpr char large_name[] = "org.example.codet.large";
constexpr char note[] = "org.example.codet.note";
void set_attribute(const fs::path &path, const char *name, const std::string &value) {
  if (::setxattr(path.c_str(), name, value.data(), value.size(), 0, 0))
    throw std::system_error(errno, std::generic_category(), "set test attribute");
}
std::string get_attribute(const fs::path &path, const char *name) {
  const auto size = ::getxattr(path.c_str(), name, nullptr, 0, 0, 0);
  if (size < 0)
    throw std::system_error(errno, std::generic_category(), "size test attribute");
  std::string value(static_cast<size_t>(size), '\0');
  if (::getxattr(path.c_str(), name, value.data(), value.size(), 0, 0) != size)
    throw Error("read test attribute");
  return value;
}

TEST(PatchMetadataPolicy, DeleteWithOversizedAttributeStillChecksReadableMetadata) {
  const std::string large(2U * 1024 * 1024, 'q');
  for (bool competing_edit : {false, true}) {
    SCOPED_TRACE(competing_edit);
    TempDirectory dir;
    NativeFileSystem files;
    const auto src = dir.root / "source", late = dir.root / "late";
    files.atomic_write(src, "before");
    const auto original = identity(src);
    set_attribute(src, large_name, large);
    set_attribute(src, note, "before");
    MetadataOps ops;
    bool edited = false, failed_late = false;
    ops.before_retire = [&](const fs::path &path) {
      if (competing_edit && path == src) {
        set_attribute(src, note, "writer");
        edited = true;
      }
    };
    ops.before_link = [&](const fs::path &path) {
      if (path == late) {
        EXPECT_FALSE(fs::exists(src));
        failed_late = true;
        throw Error("later injected failure");
      }
    };
    EXPECT_THROW(publish_native_patch({{src, {}, digest("before"), {}}, {{}, late, {}, "later"}},
                                      Cancellation{}, ops),
                 Error);
    EXPECT_EQ(edited, competing_edit);
    EXPECT_EQ(failed_late, !competing_edit);
    EXPECT_EQ(identity(src), original);
    EXPECT_EQ(get_attribute(src, large_name), large);
    EXPECT_EQ(get_attribute(src, note), competing_edit ? "writer" : "before");
    EXPECT_EQ(files.read(src), "before");
  }
}

TEST(PatchMetadataPolicy, PublishedAddAndUpdateAcceptNewAppAttributesButRollbackPreservesThem) {
  const std::string payload(2U * 1024 * 1024, 'a');
  for (bool add : {false, true}) {
    for (bool rollback : {false, true}) {
      SCOPED_TRACE(add);
      SCOPED_TRACE(rollback);
      TempDirectory dir;
      NativeFileSystem files;
      const auto target = dir.root / "target", late = dir.root / "late";
      if (!add)
        files.atomic_write(target, "before");
      const PatchChange change = add ? PatchChange{{}, target, {}, "after"}
                                     : PatchChange{target, target, digest("before"), "after"};
      std::vector<PatchChange> changes{change};
      MetadataOps ops;
      bool annotated = false, failed_late = false, displaced_annotation = false;
      ops.before_retire = [&](const fs::path &path) {
        displaced_annotation |= annotated && path == target;
      };
      ops.after_link = [&](const fs::path &path) {
        if (path == target && !annotated) {
          set_attribute(target, note, payload);
          annotated = true;
        }
      };
      if (rollback) {
        changes.push_back({{}, late, {}, "later"});
        ops.before_link = [&](const fs::path &path) {
          if (path == late) {
            EXPECT_EQ(files.read(target), "after");
            failed_late = true;
            throw Error("later injected failure");
          }
        };
        try {
          publish_native_patch(changes, Cancellation{}, ops);
          FAIL() << "expected rollback conflict";
        } catch (const Error &error) {
          EXPECT_NE(std::string(error.what()).find("rollback needs attention"), std::string::npos);
        }
        EXPECT_TRUE(failed_late);
      } else {
        ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
      }
      ASSERT_TRUE(annotated);
      EXPECT_FALSE(displaced_annotation);
      EXPECT_EQ(files.read(target), "after");
      EXPECT_EQ(get_attribute(target, note), payload);
    }
  }
}

TEST(PatchMetadataPolicy, RollbackRechecksUnverifiedPublicationAfterMetadataFailure) {
  for (const bool add : {false, true}) {
    for (const std::string edit : {"none", "contents", "attribute"}) {
      SCOPED_TRACE(add);
      SCOPED_TRACE(edit);
      TempDirectory dir;
      NativeFileSystem files;
      const auto target = dir.root / "target";
      if (!add)
        files.atomic_write(target, "before");
      MetadataOps ops;
      bool linked = false, failed_read = false;
      ops.after_link = [&](const fs::path &path) { linked |= path == target; };
      ops.reading_acl = [&](const fs::path &path) {
        if (path != target || !linked || failed_read)
          return;
        failed_read = true;
        EXPECT_EQ(files.read(target), "after");
        if (edit == "contents") {
          std::ofstream writer(target);
          writer << "by another writer";
        } else if (edit == "attribute")
          set_attribute(target, note, "by another writer");
        throw std::system_error(EIO, std::generic_category(), "injected post-link read failure");
      };
      const auto change = add ? PatchChange{{}, target, {}, "after"}
                              : PatchChange{target, target, digest("before"), "after"};
      try {
        publish_native_patch({change}, Cancellation{}, ops);
        FAIL() << "expected post-link read error";
      } catch (const Error &error) {
        const std::string detail = error.what();
        EXPECT_NE(detail.find("injected post-link read failure"), std::string::npos);
        EXPECT_EQ(detail.find("rollback needs attention") != std::string::npos, edit != "none");
        if (!add && edit != "none") {
          EXPECT_NE(detail.find("(before-image: "), std::string::npos);
        }
      }
      ASSERT_TRUE(failed_read);
      if (edit == "attribute") {
        EXPECT_EQ(files.read(target), "after");
        EXPECT_EQ(get_attribute(target, note), "by another writer");
      } else if (edit == "contents") {
        EXPECT_EQ(files.read(target), "by another writer");
      } else if (add) {
        EXPECT_FALSE(fs::exists(target));
      } else {
        EXPECT_EQ(files.read(target), "before");
      }
    }
  }
}

TEST(PatchMetadataPolicy, MoveRejectsNewAnnotationsBeforeRemovingItsSource) {
  TempDirectory dir;
  NativeFileSystem files;
  const auto src = dir.root / "source", dst = dir.root / "destination";
  files.atomic_write(src, "before");
  const auto original = identity(src);
  MetadataOps ops;
  bool annotated = false, retired_source = false;
  ops.after_link = [&](const fs::path &path) {
    if (path == dst && !annotated) {
      set_attribute(dst, note, "writer");
      annotated = true;
    }
  };
  ops.before_retire = [&](const fs::path &path) { retired_source |= path == src; };
  EXPECT_THROW(publish_native_patch({{src, dst, digest("before"), "after"}}, Cancellation{}, ops),
               Error);
  ASSERT_TRUE(annotated);
  EXPECT_FALSE(retired_source);
  EXPECT_EQ(identity(src), original);
  EXPECT_EQ(files.read(src), "before");
  EXPECT_EQ(files.read(dst), "after");
  EXPECT_EQ(get_attribute(dst, note), "writer");
}

TEST(PatchMetadataPolicy, PublicationRetriesAnUnstableMetadataReadWhileRecheckingFileContents) {
  for (bool edit_bytes : {false, true}) {
    SCOPED_TRACE(edit_bytes);
    TempDirectory dir;
    NativeFileSystem files;
    const auto dst = dir.root / "added";
    MetadataOps ops;
    int observations = 0;
    ops.reading_acl = [&](const fs::path &path) {
      if (path == dst && ++observations == 1) {
        set_attribute(dst, note, "writer");
        if (edit_bytes) {
          std::ofstream out(dst);
          out << "other";
          out.close();
          ASSERT_TRUE(out);
        }
        throw std::system_error(ERANGE, std::generic_category(), "metadata changed while sampled");
      }
    };
    const std::vector<PatchChange> changes{{{}, dst, {}, "after"}};
    if (edit_bytes) {
      EXPECT_THROW(publish_native_patch(changes, Cancellation{}, ops), Error);
    } else {
      ASSERT_NO_THROW(publish_native_patch(changes, Cancellation{}, ops));
      EXPECT_EQ(observations, 2);
    }
    EXPECT_EQ(files.read(dst), edit_bytes ? "other" : "after");
    EXPECT_EQ(get_attribute(dst, note), "writer");
  }
}

TEST(PatchMetadataPolicy, PublishedUpdateRejectsChangesToExpectedOrReservedAttributes) {
  for (const std::string change : {"changed", "removed", "reserved", "unqualified"}) {
    SCOPED_TRACE(change);
    TempDirectory dir;
    NativeFileSystem files;
    const auto target = dir.root / "target";
    files.atomic_write(target, "before");
    set_attribute(target, note, "original");
    MetadataOps ops;
    bool injected = false;
    ops.after_link = [&](const fs::path &path) {
      if (path != target || injected)
        return;
      if (change == "removed") {
        ASSERT_EQ(::removexattr(target.c_str(), note, 0), 0);
      } else {
        const auto *name = change == "changed"    ? note
                           : change == "reserved" ? "com.apple.codet.test"
                                                  : "unqualified";
        set_attribute(target, name, "writer");
      }
      injected = true;
    };
    EXPECT_THROW(
        publish_native_patch({{target, target, digest("before"), "after"}}, Cancellation{}, ops),
        Error);
    ASSERT_TRUE(injected);
    EXPECT_EQ(files.read(target), "after");
    if (change == "removed") {
      EXPECT_EQ(::getxattr(target.c_str(), note, nullptr, 0, 0, 0), -1);
      EXPECT_EQ(errno, ENOATTR);
    } else {
      const auto *name = change == "changed"    ? note
                         : change == "reserved" ? "com.apple.codet.test"
                                                : "unqualified";
      EXPECT_EQ(get_attribute(target, name), "writer");
    }
  }
}
#endif
} // namespace
