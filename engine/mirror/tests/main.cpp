#include "check.hpp"

#include <cstdlib>
#include <filesystem>
#include <fstream>

int main(int argc, char** argv) try {
	if (argc == 2 && std::string_view(argv[1]) == "--unit") {
		checks::checkCodec();
		checks::checkTrees();
	} else {
		std::string first;
		auto rig = std::getenv("LINDA_RIG");
		if (!(rig && std::string_view(rig) == "1" && std::getline(std::ifstream("/proc/1/comm"), first) &&
				first == "bwrap" && !std::filesystem::exists("/run/user"))) {
			std::cerr << "Run the peer tests inside tests/linux/rig\n";
			return 2;
		}
		checks::checkTransport();
		checks::checkWalks();
	}
	std::cout << "mirror checks passed\n";
	return 0;
} catch (const std::exception& e) {
	std::cerr << e.what() << '\n';
	return 1;
}
