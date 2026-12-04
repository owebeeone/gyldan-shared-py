// Records 3 reader. Frozen TAUT-generated codecs from Core records 3 for the
// six changed messages. All other messages retain their records 3 wire shape.
#pragma once
#include <gyldan/core/generated/cpp/api.hpp>

namespace journal_v3 {
struct Child {
  std::string_view handle;
  std::vector<std::string_view> parents;
  long long mode;
  std::vector<::taut::Layer> version;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(4);
    __b.uint(1);
    __b.bytes(handle);
    __b.uint(2);
    __b.array(parents.size());
    for (const auto& __x : parents) { __b.bytes(__x); }
    __b.uint(3);
    __b.integer(mode);
    __b.uint(4);
    __b.array(version.size());
    for (const auto& __x : version) { __x.to_cbor(__b); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Child> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::Child __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__field_1.error); }
    auto __decoded_1 = (*__field_1.value).try_bytes();
    if (!__decoded_1) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_1.error); }
    __v.handle = __decoded_1.value;
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__field_2.error); }
    auto __decoded_2_arr = (*__field_2.value).try_array();
    if (!__decoded_2_arr) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_2_arr.error); }
    __v.parents.clear();
    for (const auto& __x : *__decoded_2_arr.value) {
      std::string_view __decoded_2_item{};
      auto __decoded_2_elem = (__x).try_bytes();
      if (!__decoded_2_elem) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_2_elem.error); }
      __decoded_2_item = __decoded_2_elem.value;
      __v.parents.push_back(__decoded_2_item);
    }
    auto __field_3 = __c.try_get(3);
    if (!__field_3) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__field_3.error); }
    auto __decoded_3 = (*__field_3.value).try_int();
    if (!__decoded_3) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_3.error); }
    __v.mode = __decoded_3.value;
    auto __field_4 = __c.try_get(4);
    if (!__field_4) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__field_4.error); }
    auto __decoded_4_arr = (*__field_4.value).try_array();
    if (!__decoded_4_arr) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_4_arr.error); }
    __v.version.clear();
    for (const auto& __x : *__decoded_4_arr.value) {
      ::taut::Layer __decoded_4_item{};
      auto __decoded_4_elem_msg = ::taut::Layer::try_from_cbor(__x);
      if (!__decoded_4_elem_msg) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__decoded_4_elem_msg.error); }
      __decoded_4_item = __decoded_4_elem_msg.value;
      __v.version.push_back(__decoded_4_item);
    }
    return ::taut::DecodeResult<::journal_v3::Child>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Child> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::Child::max_depth, ::journal_v3::Child::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::Child>::fail(__tree.error); }
    return ::journal_v3::Child::try_from_cbor(__tree.value);
  }
};

struct Begin {
  std::string_view handle;
  std::vector<::taut::Layer> version;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(2);
    __b.uint(1);
    __b.bytes(handle);
    __b.uint(2);
    __b.array(version.size());
    for (const auto& __x : version) { __x.to_cbor(__b); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Begin> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::Begin __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__field_1.error); }
    auto __decoded_1 = (*__field_1.value).try_bytes();
    if (!__decoded_1) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__decoded_1.error); }
    __v.handle = __decoded_1.value;
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__field_2.error); }
    auto __decoded_2_arr = (*__field_2.value).try_array();
    if (!__decoded_2_arr) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__decoded_2_arr.error); }
    __v.version.clear();
    for (const auto& __x : *__decoded_2_arr.value) {
      ::taut::Layer __decoded_2_item{};
      auto __decoded_2_elem_msg = ::taut::Layer::try_from_cbor(__x);
      if (!__decoded_2_elem_msg) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__decoded_2_elem_msg.error); }
      __decoded_2_item = __decoded_2_elem_msg.value;
      __v.version.push_back(__decoded_2_item);
    }
    return ::taut::DecodeResult<::journal_v3::Begin>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Begin> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::Begin::max_depth, ::journal_v3::Begin::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::Begin>::fail(__tree.error); }
    return ::journal_v3::Begin::try_from_cbor(__tree.value);
  }
};

struct Merge {
  std::string_view source;
  std::string_view destination;
  std::vector<::taut::Layer> source_version;
  std::vector<::taut::Layer> destination_version;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(4);
    __b.uint(1);
    __b.bytes(source);
    __b.uint(2);
    __b.bytes(destination);
    __b.uint(3);
    __b.array(source_version.size());
    for (const auto& __x : source_version) { __x.to_cbor(__b); }
    __b.uint(4);
    __b.array(destination_version.size());
    for (const auto& __x : destination_version) { __x.to_cbor(__b); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Merge> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::Merge __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__field_1.error); }
    auto __decoded_1 = (*__field_1.value).try_bytes();
    if (!__decoded_1) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_1.error); }
    __v.source = __decoded_1.value;
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__field_2.error); }
    auto __decoded_2 = (*__field_2.value).try_bytes();
    if (!__decoded_2) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_2.error); }
    __v.destination = __decoded_2.value;
    auto __field_3 = __c.try_get(3);
    if (!__field_3) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__field_3.error); }
    auto __decoded_3_arr = (*__field_3.value).try_array();
    if (!__decoded_3_arr) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_3_arr.error); }
    __v.source_version.clear();
    for (const auto& __x : *__decoded_3_arr.value) {
      ::taut::Layer __decoded_3_item{};
      auto __decoded_3_elem_msg = ::taut::Layer::try_from_cbor(__x);
      if (!__decoded_3_elem_msg) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_3_elem_msg.error); }
      __decoded_3_item = __decoded_3_elem_msg.value;
      __v.source_version.push_back(__decoded_3_item);
    }
    auto __field_4 = __c.try_get(4);
    if (!__field_4) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__field_4.error); }
    auto __decoded_4_arr = (*__field_4.value).try_array();
    if (!__decoded_4_arr) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_4_arr.error); }
    __v.destination_version.clear();
    for (const auto& __x : *__decoded_4_arr.value) {
      ::taut::Layer __decoded_4_item{};
      auto __decoded_4_elem_msg = ::taut::Layer::try_from_cbor(__x);
      if (!__decoded_4_elem_msg) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__decoded_4_elem_msg.error); }
      __decoded_4_item = __decoded_4_elem_msg.value;
      __v.destination_version.push_back(__decoded_4_item);
    }
    return ::taut::DecodeResult<::journal_v3::Merge>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Merge> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::Merge::max_depth, ::journal_v3::Merge::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::Merge>::fail(__tree.error); }
    return ::journal_v3::Merge::try_from_cbor(__tree.value);
  }
};

struct Record {
  ::taut::RecordKind kind;
  std::optional<::taut::Root> root;
  std::optional<::journal_v3::Child> child;
  std::optional<::taut::Close> close;
  std::optional<::journal_v3::Begin> begin;
  std::optional<::taut::Create> create;
  std::optional<::taut::Set> set;
  std::optional<::taut::Remove> remove;
  std::optional<::taut::SetStore> set_store;
  std::optional<::journal_v3::Merge> merge;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(10);
    __b.uint(1);
    __b.integer(static_cast<long long>(kind));
    __b.uint(2);
    if (root.has_value()) { (*root).to_cbor(__b); } else { __b.null_(); }
    __b.uint(3);
    if (child.has_value()) { (*child).to_cbor(__b); } else { __b.null_(); }
    __b.uint(4);
    if (close.has_value()) { (*close).to_cbor(__b); } else { __b.null_(); }
    __b.uint(5);
    if (begin.has_value()) { (*begin).to_cbor(__b); } else { __b.null_(); }
    __b.uint(6);
    if (create.has_value()) { (*create).to_cbor(__b); } else { __b.null_(); }
    __b.uint(7);
    if (set.has_value()) { (*set).to_cbor(__b); } else { __b.null_(); }
    __b.uint(8);
    if (remove.has_value()) { (*remove).to_cbor(__b); } else { __b.null_(); }
    __b.uint(9);
    if (set_store.has_value()) { (*set_store).to_cbor(__b); } else { __b.null_(); }
    __b.uint(10);
    if (merge.has_value()) { (*merge).to_cbor(__b); } else { __b.null_(); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Record> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::Record __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_1.error); }
    auto __decoded_1_wire = (*__field_1.value).try_int();
    if (!__decoded_1_wire) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_1_wire.error); }
    auto __decoded_1_enum = ::taut::try_RecordKind_from_wire(__decoded_1_wire.value);
    if (!__decoded_1_enum) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_1_enum.error); }
    __v.kind = __decoded_1_enum.value;
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_2.error); }
    if (__field_2.value->is_null()) {
      __v.root = std::nullopt;
    } else {
      ::taut::Root __value_2{};
      auto __decoded_2_msg = ::taut::Root::try_from_cbor(*__field_2.value);
      if (!__decoded_2_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_2_msg.error); }
      __value_2 = __decoded_2_msg.value;
      __v.root = __value_2;
    }
    auto __field_3 = __c.try_get(3);
    if (!__field_3) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_3.error); }
    if (__field_3.value->is_null()) {
      __v.child = std::nullopt;
    } else {
      ::journal_v3::Child __value_3{};
      auto __decoded_3_msg = ::journal_v3::Child::try_from_cbor(*__field_3.value);
      if (!__decoded_3_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_3_msg.error); }
      __value_3 = __decoded_3_msg.value;
      __v.child = __value_3;
    }
    auto __field_4 = __c.try_get(4);
    if (!__field_4) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_4.error); }
    if (__field_4.value->is_null()) {
      __v.close = std::nullopt;
    } else {
      ::taut::Close __value_4{};
      auto __decoded_4_msg = ::taut::Close::try_from_cbor(*__field_4.value);
      if (!__decoded_4_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_4_msg.error); }
      __value_4 = __decoded_4_msg.value;
      __v.close = __value_4;
    }
    auto __field_5 = __c.try_get(5);
    if (!__field_5) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_5.error); }
    if (__field_5.value->is_null()) {
      __v.begin = std::nullopt;
    } else {
      ::journal_v3::Begin __value_5{};
      auto __decoded_5_msg = ::journal_v3::Begin::try_from_cbor(*__field_5.value);
      if (!__decoded_5_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_5_msg.error); }
      __value_5 = __decoded_5_msg.value;
      __v.begin = __value_5;
    }
    auto __field_6 = __c.try_get(6);
    if (!__field_6) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_6.error); }
    if (__field_6.value->is_null()) {
      __v.create = std::nullopt;
    } else {
      ::taut::Create __value_6{};
      auto __decoded_6_msg = ::taut::Create::try_from_cbor(*__field_6.value);
      if (!__decoded_6_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_6_msg.error); }
      __value_6 = __decoded_6_msg.value;
      __v.create = __value_6;
    }
    auto __field_7 = __c.try_get(7);
    if (!__field_7) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_7.error); }
    if (__field_7.value->is_null()) {
      __v.set = std::nullopt;
    } else {
      ::taut::Set __value_7{};
      auto __decoded_7_msg = ::taut::Set::try_from_cbor(*__field_7.value);
      if (!__decoded_7_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_7_msg.error); }
      __value_7 = __decoded_7_msg.value;
      __v.set = __value_7;
    }
    auto __field_8 = __c.try_get(8);
    if (!__field_8) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_8.error); }
    if (__field_8.value->is_null()) {
      __v.remove = std::nullopt;
    } else {
      ::taut::Remove __value_8{};
      auto __decoded_8_msg = ::taut::Remove::try_from_cbor(*__field_8.value);
      if (!__decoded_8_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_8_msg.error); }
      __value_8 = __decoded_8_msg.value;
      __v.remove = __value_8;
    }
    auto __field_9 = __c.try_get(9);
    if (!__field_9) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_9.error); }
    if (__field_9.value->is_null()) {
      __v.set_store = std::nullopt;
    } else {
      ::taut::SetStore __value_9{};
      auto __decoded_9_msg = ::taut::SetStore::try_from_cbor(*__field_9.value);
      if (!__decoded_9_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_9_msg.error); }
      __value_9 = __decoded_9_msg.value;
      __v.set_store = __value_9;
    }
    auto __field_10 = __c.try_get(10);
    if (!__field_10) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__field_10.error); }
    if (__field_10.value->is_null()) {
      __v.merge = std::nullopt;
    } else {
      ::journal_v3::Merge __value_10{};
      auto __decoded_10_msg = ::journal_v3::Merge::try_from_cbor(*__field_10.value);
      if (!__decoded_10_msg) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__decoded_10_msg.error); }
      __value_10 = __decoded_10_msg.value;
      __v.merge = __value_10;
    }
    return ::taut::DecodeResult<::journal_v3::Record>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::Record> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::Record::max_depth, ::journal_v3::Record::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::Record>::fail(__tree.error); }
    return ::journal_v3::Record::try_from_cbor(__tree.value);
  }
};

struct MapActivation {
  ::taut::Layer owner;
  std::string_view scope;
  std::vector<::taut::Layer> before;
  std::string_view instance;
  std::string_view concept_id;
  std::string_view definition;
  std::string_view property;
  std::vector<::taut::BindingSource> binding_sources;
  std::vector<::taut::ActivationEntry> entries;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(9);
    __b.uint(1);
    owner.to_cbor(__b);
    __b.uint(2);
    __b.bytes(scope);
    __b.uint(3);
    __b.array(before.size());
    for (const auto& __x : before) { __x.to_cbor(__b); }
    __b.uint(4);
    __b.bytes(instance);
    __b.uint(5);
    __b.bytes(concept_id);
    __b.uint(6);
    __b.bytes(definition);
    __b.uint(7);
    __b.bytes(property);
    __b.uint(8);
    __b.array(binding_sources.size());
    for (const auto& __x : binding_sources) { __x.to_cbor(__b); }
    __b.uint(9);
    __b.array(entries.size());
    for (const auto& __x : entries) { __x.to_cbor(__b); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::MapActivation> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::MapActivation __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_1.error); }
    auto __decoded_1_msg = ::taut::Layer::try_from_cbor(*__field_1.value);
    if (!__decoded_1_msg) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_1_msg.error); }
    __v.owner = __decoded_1_msg.value;
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_2.error); }
    auto __decoded_2 = (*__field_2.value).try_bytes();
    if (!__decoded_2) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_2.error); }
    __v.scope = __decoded_2.value;
    auto __field_3 = __c.try_get(3);
    if (!__field_3) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_3.error); }
    auto __decoded_3_arr = (*__field_3.value).try_array();
    if (!__decoded_3_arr) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_3_arr.error); }
    __v.before.clear();
    for (const auto& __x : *__decoded_3_arr.value) {
      ::taut::Layer __decoded_3_item{};
      auto __decoded_3_elem_msg = ::taut::Layer::try_from_cbor(__x);
      if (!__decoded_3_elem_msg) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_3_elem_msg.error); }
      __decoded_3_item = __decoded_3_elem_msg.value;
      __v.before.push_back(__decoded_3_item);
    }
    auto __field_4 = __c.try_get(4);
    if (!__field_4) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_4.error); }
    auto __decoded_4 = (*__field_4.value).try_bytes();
    if (!__decoded_4) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_4.error); }
    __v.instance = __decoded_4.value;
    auto __field_5 = __c.try_get(5);
    if (!__field_5) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_5.error); }
    auto __decoded_5 = (*__field_5.value).try_bytes();
    if (!__decoded_5) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_5.error); }
    __v.concept_id = __decoded_5.value;
    auto __field_6 = __c.try_get(6);
    if (!__field_6) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_6.error); }
    auto __decoded_6 = (*__field_6.value).try_bytes();
    if (!__decoded_6) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_6.error); }
    __v.definition = __decoded_6.value;
    auto __field_7 = __c.try_get(7);
    if (!__field_7) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_7.error); }
    auto __decoded_7 = (*__field_7.value).try_bytes();
    if (!__decoded_7) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_7.error); }
    __v.property = __decoded_7.value;
    auto __field_8 = __c.try_get(8);
    if (!__field_8) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_8.error); }
    auto __decoded_8_arr = (*__field_8.value).try_array();
    if (!__decoded_8_arr) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_8_arr.error); }
    __v.binding_sources.clear();
    for (const auto& __x : *__decoded_8_arr.value) {
      ::taut::BindingSource __decoded_8_item{};
      auto __decoded_8_elem_msg = ::taut::BindingSource::try_from_cbor(__x);
      if (!__decoded_8_elem_msg) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_8_elem_msg.error); }
      __decoded_8_item = __decoded_8_elem_msg.value;
      __v.binding_sources.push_back(__decoded_8_item);
    }
    auto __field_9 = __c.try_get(9);
    if (!__field_9) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__field_9.error); }
    auto __decoded_9_arr = (*__field_9.value).try_array();
    if (!__decoded_9_arr) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_9_arr.error); }
    __v.entries.clear();
    for (const auto& __x : *__decoded_9_arr.value) {
      ::taut::ActivationEntry __decoded_9_item{};
      auto __decoded_9_elem_msg = ::taut::ActivationEntry::try_from_cbor(__x);
      if (!__decoded_9_elem_msg) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__decoded_9_elem_msg.error); }
      __decoded_9_item = __decoded_9_elem_msg.value;
      __v.entries.push_back(__decoded_9_item);
    }
    return ::taut::DecodeResult<::journal_v3::MapActivation>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::MapActivation> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::MapActivation::max_depth, ::journal_v3::MapActivation::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::MapActivation>::fail(__tree.error); }
    return ::journal_v3::MapActivation::try_from_cbor(__tree.value);
  }
};

struct CommitBody {
  std::optional<::taut::BigIntValue> change;
  ::taut::BigIntValue after_change;
  std::vector<::taut::Decision> decisions;
  std::vector<std::string_view> creations;
  std::vector<::journal_v3::MapActivation> map_activations;
  static constexpr std::size_t max_depth = 32;
  static constexpr std::optional<std::size_t> max_encoded_len = std::nullopt;
  constexpr void to_cbor(::taut::Buf& __b) const {
    __b.map(5);
    __b.uint(1);
    if (change.has_value()) { __b.bigint((*change)); } else { __b.null_(); }
    __b.uint(2);
    __b.bigint(after_change);
    __b.uint(3);
    __b.array(decisions.size());
    for (const auto& __x : decisions) { __x.to_cbor(__b); }
    __b.uint(4);
    __b.array(creations.size());
    for (const auto& __x : creations) { __b.bytes(__x); }
    __b.uint(5);
    __b.array(map_activations.size());
    for (const auto& __x : map_activations) { __x.to_cbor(__b); }
  }
  static constexpr ::taut::DecodeResult<::journal_v3::CommitBody> try_from_cbor(const ::taut::Cbor& __c) {
    ::journal_v3::CommitBody __v{};
    auto __map = __c.try_map();  // a message is a map, even one with no fields
    if (!__map) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__map.error); }
    auto __field_1 = __c.try_get(1);
    if (!__field_1) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__field_1.error); }
    if (__field_1.value->is_null()) {
      __v.change = std::nullopt;
    } else {
      ::taut::BigIntValue __value_1{};
      auto __decoded_1 = (*__field_1.value).try_bigint();
      if (!__decoded_1) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_1.error); }
      __value_1 = __decoded_1.value;
      __v.change = __value_1;
    }
    auto __field_2 = __c.try_get(2);
    if (!__field_2) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__field_2.error); }
    auto __decoded_2 = (*__field_2.value).try_bigint();
    if (!__decoded_2) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_2.error); }
    __v.after_change = __decoded_2.value;
    auto __field_3 = __c.try_get(3);
    if (!__field_3) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__field_3.error); }
    auto __decoded_3_arr = (*__field_3.value).try_array();
    if (!__decoded_3_arr) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_3_arr.error); }
    __v.decisions.clear();
    for (const auto& __x : *__decoded_3_arr.value) {
      ::taut::Decision __decoded_3_item{};
      auto __decoded_3_elem_msg = ::taut::Decision::try_from_cbor(__x);
      if (!__decoded_3_elem_msg) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_3_elem_msg.error); }
      __decoded_3_item = __decoded_3_elem_msg.value;
      __v.decisions.push_back(__decoded_3_item);
    }
    auto __field_4 = __c.try_get(4);
    if (!__field_4) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__field_4.error); }
    auto __decoded_4_arr = (*__field_4.value).try_array();
    if (!__decoded_4_arr) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_4_arr.error); }
    __v.creations.clear();
    for (const auto& __x : *__decoded_4_arr.value) {
      std::string_view __decoded_4_item{};
      auto __decoded_4_elem = (__x).try_bytes();
      if (!__decoded_4_elem) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_4_elem.error); }
      __decoded_4_item = __decoded_4_elem.value;
      __v.creations.push_back(__decoded_4_item);
    }
    auto __field_5 = __c.try_get(5);
    if (!__field_5) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__field_5.error); }
    auto __decoded_5_arr = (*__field_5.value).try_array();
    if (!__decoded_5_arr) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_5_arr.error); }
    __v.map_activations.clear();
    for (const auto& __x : *__decoded_5_arr.value) {
      ::journal_v3::MapActivation __decoded_5_item{};
      auto __decoded_5_elem_msg = ::journal_v3::MapActivation::try_from_cbor(__x);
      if (!__decoded_5_elem_msg) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__decoded_5_elem_msg.error); }
      __decoded_5_item = __decoded_5_elem_msg.value;
      __v.map_activations.push_back(__decoded_5_item);
    }
    return ::taut::DecodeResult<::journal_v3::CommitBody>::success(__v);
  }
  static constexpr ::taut::DecodeResult<::journal_v3::CommitBody> try_decode(std::string_view __data) {
    auto __tree = ::taut::try_decode(__data, ::journal_v3::CommitBody::max_depth, ::journal_v3::CommitBody::max_encoded_len);
    if (!__tree) { return ::taut::DecodeResult<::journal_v3::CommitBody>::fail(__tree.error); }
    return ::journal_v3::CommitBody::try_from_cbor(__tree.value);
  }
};
} // namespace journal_v3
