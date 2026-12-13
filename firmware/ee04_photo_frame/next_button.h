#pragma once

#include <cstdint>

namespace photo_frame {

enum class FrameTrigger { reset, timer, nextButton };

constexpr bool shouldAdvance(FrameTrigger trigger, bool previouslyDisplayed) {
  return trigger == FrameTrigger::nextButton ||
         (trigger == FrameTrigger::timer && previouslyDisplayed);
}

constexpr std::uint32_t kButtonDebounceMs = 30;

// Report one edge per deliberate press. Unsigned elapsed time also works
// when millis() wraps. Priming with a held button never generates an edge.
class NextButton {
 public:
  void prime(bool pressed, std::uint32_t now) {
    stablePressed_ = candidatePressed_ = pressed;
    changedAt_ = now;
  }

  bool update(bool pressed, std::uint32_t now) {
    if (pressed != candidatePressed_) {
      candidatePressed_ = pressed;
      changedAt_ = now;
    }
    if (candidatePressed_ == stablePressed_ || now - changedAt_ < kButtonDebounceMs) {
      return false;
    }
    stablePressed_ = candidatePressed_;
    return stablePressed_;
  }

 private:
  bool stablePressed_ = false;
  bool candidatePressed_ = false;
  std::uint32_t changedAt_ = 0;
};

}  // namespace photo_frame
