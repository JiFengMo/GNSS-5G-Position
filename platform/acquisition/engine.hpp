#pragma once
#include "drivers/radio.hpp"
#include <deque>
#include <mutex>
#include <optional>

namespace toa {
// Commands are parsed independently from the producer. A stop never has to
// wait for the normal command queue, even while a controller is disconnected.
class Controls {
public:
    void configure(int heartbeatMs);
    void submit(const Object& command);
    std::optional<Object> next();
    void stop(bool abnormal=false);
    bool stopping() const;
    bool lost() const;
private:
    std::atomic<bool> requested{false},failure{false};
    std::atomic<qint64> deadline{0};
    qint64 interval=0;
    std::mutex lock;
    std::deque<Object> pending;
};
Object run(const Options& o,Controls& commands,Publish out);
Object verifyTx(const QString& path);
} // namespace toa
